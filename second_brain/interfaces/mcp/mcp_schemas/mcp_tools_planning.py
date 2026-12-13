"""MCP tool schemas for project updates, plans, Gantt, tasks, and OKRs."""

from __future__ import annotations

from typing import Any


def _plan_list_options() -> dict[str, Any]:
    return {
        "status": {"type": "string", "enum": ["active", "closed"], "description": "Filter list before paging."},
        "include_counts": {
            "type": "boolean", "default": False,
            "description": "For list, sort by descending taskCount (distinct member IDs). Use summary for verified counts.",
        },
    }


def tool_project_updates() -> dict[str, Any]:
    return {
        "name": "project_updates",
        "description": (
            "Read or write source-backed briefs, desk items («На столе»), and events for projects and directions, "
            "close desk items, or rotate history archives (quarterly for projects, monthly for directions)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["read", "write", "close_desk", "archive_history"]},
                "id": {"type": "string"},
                "revision": {"type": "string"},
                "field": {"type": "string", "enum": ["brief", "desk", "event"]},
                "text": {"type": "string"},
                "date": {"type": "string"},
                "actor": {"type": "string", "enum": ["ai", "manual"], "default": "ai"},
                "accepted_manual_revision": {"type": "string"},
                "entry_id": {"type": "string"},
                "resolution": {"type": "string"},
                "record_event": {"type": "boolean", "default": True},
                "sources": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "line": {"type": "integer", "minimum": 1},
                            "quote": {"type": "string"},
                        },
                        "required": ["path", "line"],
                    },
                },
                "include_archived": {"type": "boolean", "default": True},
                "start": {"type": "string"},
                "end": {"type": "string"},
                "as_of": {"type": "string"},
                "apply": {"type": "string"},
                "auto_archive": {"type": "boolean", "default": False},
                "reviewed_links": {"type": ["object", "array"]},
                "compact": {"type": "boolean", "default": False, "description": "Return compact citations without raw quote bloat on action='read'."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "offset": {"type": "integer", "minimum": 0},
            },
            "required": ["action", "id"],
        },
    }


def tool_plan_gantt() -> dict[str, Any]:
    return {
        "name": "plan_gantt",
        "description": (
            "List, view, create, and close plans, inspect plan tree/activity/project Gantt, "
            "manage hierarchy/scope/project membership, and review Gantt feedback."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "list",
                        "summary",
                        "view",
                        "project_gantt",
                        "create",
                        "set_project",
                        "close_preview",
                        "close_apply",
                        "feedback",
                        "ack_feedback",
                        "tree",
                        "set_parent",
                        "set_scope",
                        "project_history",
                        "activity",
                        "unpackaged_activity",
                        "offplan_gantt",
                        "work_suggestions",
                        "close_with_cascade",
                    ],
                },
                "id": {"type": "string"},
                "plan_id": {"type": "string"},
                **_plan_list_options(),
                "kr_id": {"type": "string", "description": "For set_project with present=true, also link the project to this KR of the same plan atomically. Requires kr_revision."},
                "kr_revision": {"type": "string", "description": "KR revision read before the joint membership change. Requires kr_id."},
                "include_exclusions": {
                    "type": "boolean", "default": False,
                    "description": "summary only. Page distinct excludedWork and its exclusion kind/id/reason via offset.",
                },
                "project_id": {"type": "string"},
                "task_id": {"type": "string"},
                "task_ids": {"type": "array", "items": {"type": "string"}},
                "objective_id": {"type": "string"},
                "result_id": {"type": "string"},
                "objectives_offset": {"type": "integer", "minimum": 0, "description": "View goals only, starting at nextObjectivesOffset. Task pages use offset independently."},
                "include_objectives": {"type": "boolean", "description": "For 'view' with compact=true: include objectives tree (default true on offset=0, false on later pages)."},
                "compact": {"type": "boolean", "default": False, "description": "Return compact, byte-budgeted payloads for view/feedback/work_suggestions/unpackaged_activity."},
                "max_chars": {"type": "integer", "minimum": 1000, "maximum": 40000, "description": "UTF-8 byte budget (default ~8800 B when compact=true)."},
                "parent_id": {"type": ["string", "null"]},
                "kind": {"type": "string", "enum": ["task", "key_result", "objective", "group", "project"]},
                "target_kind": {"type": "string", "enum": ["project", "key_result", "task"]},
                "row_id": {"type": "string"},
                "reason": {"type": ["string", "null"]},
                "resolution": {"type": "string", "enum": ["measured", "accepted_by_stakeholder", "cancelled"]},
                "date": {"type": "string"},
                "source": {"type": "object"},
                "owner_confirmed": {"type": "boolean", "default": True},
                "include_project": {"type": "boolean", "default": True},
                "include_tasks": {"type": "boolean", "default": True},
                "include_criteria": {"type": "boolean", "default": True},
                "force_project": {"type": "boolean", "default": False},
                "dry_run": {"type": "boolean", "default": False, "description": "Preview close_with_cascade only. To preview closing a plan, use close_preview."},
                "title": {"type": "string"},
                "present": {"type": "boolean"},
                "pending": {"type": "boolean", "default": False},
                "include_standalone": {"type": "boolean", "default": False},
                "include_completed": {"type": "boolean", "default": False},
                "view": {"type": "string", "enum": ["projects", "plans", "unassigned"], "default": "projects"},
                "direction": {"type": "string"},
                "start": {"type": "string"},
                "end": {"type": "string"},
                "revision": {"type": "string"},
                "token": {"type": "string"},
                "actor": {"type": "string", "enum": ["ai", "manual"], "default": "ai"},
                "request_id": {"type": "string"},
                "match": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "offset": {"type": "integer", "minimum": 0},
            },
            "required": ["action"],
        },
    }


def tool_task_manage() -> dict[str, Any]:
    return {
        "name": "task_manage",
        "description": (
            "Create tasks, schedule dates, link dependencies, preview forecasts, update readiness and edit Gantt rows. "
            "create requires title and writes immediately. For add_to_plan supply plan_id, task_id and revision "
            "from the TARGET plan, after checking existing membership. Stop on conflict. "
            "For schedule, send id, field and value without revision to preview. "
            "Apply only with the revision from that preview. For date history use plan_read(action='task_history')."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "list",
                        "show",
                        "create",
                        "add_to_plan",
                        "schedule",
                        "dependency",
                        "scenario",
                        "readiness",
                        "gantt_edit",
                        "set_resolution",
                        "close_with_cascade",
                    ],
                },
                "id": {"type": "string"},
                "plan_id": {"type": "string"},
                "task_id": {"type": "string"},
                "task_ids": {"type": "array", "items": {"type": "string"}},
                "title": {"type": "string", "description": "Required for create. Use text for Gantt edits only."},
                "kind": {"type": "string"},
                "target_kind": {"type": "string", "enum": ["project", "key_result", "task"]},
                "resolution": {"type": "string", "enum": ["measured", "accepted_by_stakeholder", "cancelled"]},
                "include_project": {"type": "boolean", "default": True},
                "include_tasks": {"type": "boolean", "default": True},
                "include_criteria": {"type": "boolean", "default": True},
                "force_project": {"type": "boolean", "default": False},
                "dry_run": {
                    "type": "boolean", "default": False,
                    "description": "Only for close_with_cascade or revision-free schedule/scenario previews. Unsupported uses, including create, fail before writing.",
                },
                "project": {"type": "string"},
                "direction": {"type": "string"},
                "due": {"type": "string"},
                "field": {"type": "string", "description": "For schedule, choose due (agreed), forecast or completed."},
                "value": {"description": "For schedule use YYYY-MM-DD or null to clear. The date parameter does not set a task date."},
                "text": {"type": "string"},
                "date": {"type": ["string", "null"]},
                "forecast": {"type": "string"},
                "predecessor": {"type": "string"},
                "remove": {"type": "boolean", "default": False},
                "history": {"type": "boolean", "default": False},
                "manual": {"type": "boolean", "default": False},
                "changes": {"type": "boolean", "default": False, "description": "Text changes on plan, group, objective or key_result rows only."},
                "work_events": {"type": "boolean", "default": False},
                "revision": {"type": "string", "description": "For schedule/scenario, only the matching preview revision applies the change."},
                "actor": {"type": "string", "enum": ["ai", "manual"], "default": "ai"},
                "reason": {"type": "string"},
                "source": {"type": "object"},
                "sources": {"type": "array", "items": {"type": "object"}},
                "owner_confirmed": {"type": "boolean", "default": False},
                "count": {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2},
                "entry_id": {"type": "string"},
                "accepted_manual_revision": {"type": "string"},
                "review_on": {"type": "string"},
                "candidates": {"type": "boolean", "default": False},
                "request_id": {"type": "string"},
                "match": {"type": "string"},
                "compact": {"type": "boolean", "default": False, "description": "Return compact, byte-budgeted task show/list/readiness payloads."},
                "max_chars": {"type": "integer", "minimum": 1000, "maximum": 40000, "description": "UTF-8 byte budget (default ~8800 B when compact=true)."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "offset": {"type": "integer", "minimum": 0},
            },
            "required": ["action"],
        },
    }


def tool_okr_manage() -> dict[str, Any]:
    return {
        "name": "okr_manage",
        "description": (
            "Manage objectives, key results, initiatives, task/project links, wording, "
            "criteria, measurements, weights, and weighted OKR progress. For progress choose at most one of objective_id and result_id."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "board",
                        "list",
                        "show",
                        "create_objective",
                        "create_kr",
                        "link",
                        "unlink",
                        "measure",
                        "weight",
                        "progress",
                        "assign",
                        "context_project",
                        "rename",
                        "create_initiative",
                        "criterion_show",
                        "criterion_add",
                        "criterion_target",
                        "criterion_measure",
                        "criterion_weight",
                        "criterion_resolve",
                        "close_with_cascade",
                        "unpackaged_activity",
                        "work_suggestions",
                    ],
                },
                "id": {"type": "string"},
                "plan_id": {"type": "string"},
                "objective_id": {"type": "string"},
                "result_id": {"type": "string"},
                "task_id": {"type": "string"},
                "task_ids": {"type": "array", "items": {"type": "string"}},
                "compact": {"type": "boolean", "default": False},
                "max_chars": {"type": "integer", "minimum": 1000, "maximum": 40000},
                "project_id": {"type": "string"},
                "criterion_id": {"type": "string"},
                "direction": {"type": "string"},
                "start": {"type": "string"},
                "end": {"type": "string"},
                "title": {"type": "string"},
                "objective": {"type": "string"},
                "kind": {"type": "string"},
                "target_kind": {"type": "string", "enum": ["project", "key_result", "task"]},
                "resolution": {"type": "string", "enum": ["measured", "accepted_by_stakeholder", "cancelled"]},
                "reason": {"type": "string"},
                "owner_confirmed": {"type": "boolean", "default": True},
                "include_project": {"type": "boolean", "default": True},
                "include_tasks": {"type": "boolean", "default": True},
                "include_criteria": {"type": "boolean", "default": True},
                "force_project": {"type": "boolean", "default": False},
                "dry_run": {"type": "boolean", "default": False, "description": "Preview close_with_cascade only."},
                "actor": {"type": "string", "enum": ["ai", "manual"], "default": "ai"},
                "present": {"type": "boolean"},
                "primary": {"type": "boolean", "default": False},
                "operator": {"type": "string", "enum": ["<=", ">=", "="]},
                "unit": {"type": "string"},
                "target": {},
                "value": {},
                "weight": {},
                "baseline": {"type": ["boolean", "object"]},
                "date": {"type": "string"},
                "source": {"type": "object"},
                "revision": {"type": "string"},
                "request_id": {"type": "string"},
                "view": {"type": "string", "enum": ["objectives", "results", "tasks", "gaps"]},
                "details": {"type": "string", "enum": ["work", "criteria"],
                            "description": "Progress only. Scope totals and paged KR-task or KR-criterion pairs. Continue with offset=nextOffset."},
                "section": {"type": "string", "enum": ["tasks", "history", "criteria", "projects"]},
                "history": {"type": "string", "enum": ["measurements", "baselines", "targets", "resolutions"]},
                "match": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "offset": {"type": "integer", "minimum": 0},
            },
            "required": ["action"],
        },
    }


def tool_plan_read() -> dict[str, Any]:
    return {
        "name": "plan_read",
        "description": (
            "Read-only plans, Gantt, tasks, readiness, activity, suggestions and updates. "
            "For project counts use activity with view='plans', plan_id. projectCounts.distinct is the union "
            "of withTasks, explicit and krContext (can overlap). Check hierarchyRecorded and missingTaskCount. "
            "For IDs and planLink use activity with view='projects', plan_id. "
            "Use summary for whole-plan counts, status breakdown, exclusions and coverage in one call. "
            "byKind splits distinct tasks and milestones. excludedCompleted is part of completed. "
            "Check complete and readyWithoutCompleted. The plan line identifies the plan. "
            "For excluded work use summary with include_exclusions=true and follow excludedWork.nextOffset. "
            "Use list with status='active', include_counts=true to find the largest active plan. "
            "summary and view auto-select a sole active plan and intersect direction, project_id, objective_id and result_id. "
            "For view, itemsTotal counts all matches and pageSize counts this page. Follow nextOffset for tasks "
            "and nextObjectivesOffset via objectives_offset for goals. "
            "Use task_history with task_id and field='all' for separate due, forecast and completed histories. "
            "Compare eventDate with recordedAt and sources[].evidenceAt. Neither timestamp dates owner confirmation. "
            "Use field='due' for agreed date changes. scheduleHistory excludes due. "
            "Cite the task path and currentLine for its current date. JSON changes are identified by domain "
            "and revision in task_history. Do not call read_lines on Settings/State."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "list",
                        "summary",
                        "view",
                        "project_gantt",
                        "offplan_gantt",
                        "feedback",
                        "tree",
                        "project_history",
                        "activity",
                        "unpackaged_activity",
                        "work_suggestions",
                        "task_list",
                        "task_show",
                        "task_history",
                        "task_scenario",
                        "task_readiness",
                        "project_updates",
                    ],
                },
                "id": {"type": "string"},
                "plan_id": {"type": "string"},
                **_plan_list_options(),
                "project": {"type": "string", "description": "Legacy task_list alias. Prefer project_id."},
                "apply": {"type": "boolean", "const": False, "description": "task_scenario is preview-only."},
                "include_exclusions": {
                    "type": "boolean", "default": False,
                    "description": "summary only. Page distinct excludedWork and its exclusion kind/id/reason via offset.",
                },
                "project_id": {"type": "string"},
                "task_id": {"type": "string"},
                "field": {"type": "string", "enum": ["due", "forecast", "completed", "all"],
                          "description": "task_history only. Default due. Newest first per field, limit per history."},
                "as_of": {"type": "string", "description": "task_history field=all only. ISO timestamp with UTC offset. "
                          "Labels edits and original receipts by cutoff. Current values are not a historical snapshot."},
                "history_offsets": {
                    "type": "object", "additionalProperties": False,
                    "description": "task_history field=all only. Pass nextOffsets unchanged instead of offset.",
                    "properties": {name: {"type": "integer", "minimum": 0} for name in ("due", "forecast", "completed")},
                },
                "objective_id": {"type": "string"},
                "result_id": {"type": "string"},
                "objectives_offset": {"type": "integer", "minimum": 0, "description": "View goals only, starting at nextObjectivesOffset. Task pages use offset independently."},
                "include_objectives": {"type": "boolean", "description": "For 'view': include objectives tree (default true on offset=0, false on offset>0)."},
                "kind": {"type": "string"},
                "view": {"type": "string", "enum": ["projects", "plans", "unassigned"], "default": "projects"},
                "direction": {"type": "string"},
                "start": {"type": "string"},
                "end": {"type": "string"},
                "pending": {"type": "boolean", "default": False},
                "history": {"type": "boolean", "default": False, "description": "For date changes use action='task_history' and field instead."},
                "manual": {"type": "boolean", "default": False},
                "changes": {"type": "boolean", "default": False, "description": "Text changes for plan, group, objective or key_result only. Omit for task cards."},
                "work_events": {"type": "boolean", "default": False, "description": "Nested work on plan, group, objective or key_result rows only."},
                "include_archived": {"type": "boolean", "default": True},
                "include_standalone": {"type": "boolean", "default": False},
                "include_completed": {"type": "boolean", "default": False},
                "forecast": {"type": "string"},
                "review_on": {"type": "string"},
                "candidates": {"type": "boolean", "default": False},
                "compact": {"type": "boolean", "default": True, "description": "Return compact, byte-budgeted payloads (default true, <=8800 B; false preserves full fields, filters and explicit limits. For suggestions and offplan use nextOffset across all lists)."},
                "max_chars": {"type": "integer", "minimum": 1000, "maximum": 40000, "description": "UTF-8 byte budget for view/tree/feedback/task_show/task_history/task_readiness/work_suggestions/offplan_gantt/unpackaged_activity (default ~8800 B)."},
                "match": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "offset": {"type": "integer", "minimum": 0},
            },
            "required": ["action"],
        },
    }


def tool_okr_read() -> dict[str, Any]:
    return {
        "name": "okr_read",
        "description": (
            "Read-only inspection of OKR boards, objectives, key results (action='show' accepts either a KR ID or an Objective ID), "
            "criteria, weighted OKR progress, unpackaged activity outside OKR key results (action='unpackaged_activity'; start/end optional), "
            "and suggestions for off-plan projects or extra KR initiatives (action='work_suggestions'). "
            "show with section='tasks' lists task IDs and their project IDs (project absent for standalone tasks). "
            "Use plan_read(summary or view) with result_id and project_id to cross-check. "
            "For progress select either objective_id or result_id or neither. Use details='work' for all task links, "
            "weights, exclusions and contributions or details='criteria' for baselines, measurements and decisions. "
            "Use the closed plan for historical values. Show IDs, distinguish work readiness from achievement. "
            "When plan_id/id is omitted on board/progress and exactly one active plan exists, it is selected automatically. "
            "Responses default to compact=true (pass compact=false for full raw payloads)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["board", "list", "show", "progress", "criterion_show", "unpackaged_activity", "work_suggestions"],
                },
                "id": {"type": "string"},
                "plan_id": {"type": "string"},
                "objective_id": {"type": "string"},
                "result_id": {"type": "string"},
                "criterion_id": {"type": "string"},
                "direction": {"type": "string"},
                "start": {"type": "string"},
                "end": {"type": "string"},
                "view": {"type": "string", "enum": ["objectives", "results", "tasks", "gaps"]},
                "details": {"type": "string", "enum": ["work", "criteria"],
                            "description": "Progress only. Scope totals and paged KR-task or KR-criterion pairs. Continue with offset=nextOffset."},
                "section": {"type": "string", "enum": ["tasks", "history", "criteria", "projects"]},
                "history": {"type": "string", "enum": ["measurements", "baselines", "targets", "resolutions"]},
                "compact": {"type": "boolean", "default": True, "description": "Return compact OKR board/show/analytics payloads (default true; false preserves full fields, filters and explicit limits. For suggestions and offplan use nextOffset across all lists)."},
                "max_chars": {"type": "integer", "minimum": 1000, "maximum": 40000, "description": "UTF-8 byte budget for progress details/work_suggestions/unpackaged_activity (default ~8800 B)."},
                "match": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "offset": {"type": "integer", "minimum": 0},
            },
            "required": ["action"],
        },
    }
