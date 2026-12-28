"""MCP tool schemas for project updates, plans, Gantt, tasks, and OKRs."""

from __future__ import annotations

from typing import Any

from .mcp_tools_common import compact_option
from .mcp_tools_planning_ext import (
    OKR_MANAGE_EXTRA_ACTIONS,
    PLAN_GANTT_EXTRA_ACTIONS,
    okr_manage_extra_properties,
    plan_gantt_extra_properties,
)


def _plan_list_options() -> dict[str, Any]:
    return {
        "status": {
            "type": "string",
            "enum": ["draft", "active", "closed"],
            "description": "Filter list before paging, or set 'draft'/'active' on plan_gantt(action='create').",
        },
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
                "date": {"type": "string", "description": "For writes, use only with event or desk. Omit for brief."},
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
                "compact": compact_option("shorten citations on action='read'."),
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
            "manage hierarchy/scope/project membership, and review Gantt feedback. "
            "set_scope keeps the row. remove_task previews detaching task_id from plan_id and all its KRs "
            "at revision. Supply target_plan_id and target_revision to move the same card. Repeat with token to apply."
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
                        "set_metric",
                        "set_outcome",
                        "edit_report",
                        "edit_brief",
                        "save_report",
                        "set_scope",
                        "remove_task",
                        "gantt_transfer",
                        "project_history",
                        "activity",
                        "unpackaged_activity",
                        "offplan_gantt",
                        "report",
                        "metrics",
                        "outcomes",
                        "work_suggestions",
                        "close_with_cascade",
                        *PLAN_GANTT_EXTRA_ACTIONS,
                    ],
                },
                "id": {"type": "string"},
                "plan_id": {"type": "string"},
                "target_plan_id": {"type": "string", "description": "Destination plan ID for remove_task or gantt_transfer."},
                "target_objective_id": {"type": "string", "description": "Destination objective ID for gantt_transfer."},
                "target_revision": {"type": "string", "description": "Required with target_plan_id."},
                **_plan_list_options(),
                "snapshot_id": {"type": "string", "description": "Open a frozen report instead of a dated draft."},
                "legacy": {"type": "boolean", "default": False, "description": "Use legacy cells report instead of Delivery Report v2."},
                "metric_month": {"type": "string", "description": "Calendar month YYYY-MM for report or metrics."},
                "kr_id": {"type": "string", "description": "For set_project with present=true, also link the project to this KR of the same plan atomically. Requires kr_revision."},
                "criterion_id": {"type": "string"},
                "owner": {"type": "string", "enum": ["objective", "result"]},
                "owner_key": {"type": "string", "description": "outcomes or set_outcome: objective/ID or result/ID in this plan."},
                "mode": {"type": "string", "enum": ["deadline", "monthly_metric", "quarterly_metric", "metric"],
                         "description": "set_outcome replaces the outcome at the plan revision, keeping an omitted start. Only deadline accepts completion. AI only. Preserve manual decisions."},
                "due": {"type": "string", "description": "set_outcome/gantt_transfer agreed date YYYY-MM-DD. Omit for quarter/month terms."},
                "due_quarter": {"type": "string", "description": "set_outcome/gantt_transfer YYYY-QN, e.g. 2027-Q1. Exclusive with due."},
                "due_month": {"type": "string", "description": "set_outcome/gantt_transfer agreed delivery month YYYY-MM."},
                "proposed_month": {"type": "string", "description": "set_outcome proposed delivery month YYYY-MM."},
                "clear_proposal": {"type": "boolean", "default": False, "description": "set_outcome: withdraw proposed_month."},
                "clear_deadline": {"type": "boolean", "default": False, "description": "set_outcome: clear agreed due/due_quarter/due_month."},
                "customer_decision": {"type": "boolean", "default": False, "description": "set_outcome/gantt_transfer: sourced customer decision."},
                "completed": {"type": ["string", "null"], "description": "set_outcome verified completion date YYYY-MM-DD or null to clear."},
                "confirmed_on_time": {"type": "boolean", "description": "On-time confirmation without completion date."},
                "sources": {"type": "array", "items": {"type": "object"},
                            "description": "set_outcome/gantt_transfer dates and completion require verified [{path,line,quote}]. Give a reason when only classifying."},
                "short_label": {"type": "string", "maxLength": 80,
                                "description": "Optional Gantt label for set_metric. Omit to keep, empty to clear. Does not rename the criterion."},
                "points": {"type": "array", "items": {"type": "object"},
                           "description": "set_metric replaces all points [{taskId, target}] for result_id, criterion_id. null target follows KR. Requires owner and plan revision."},
                "cells": {"type": "array", "items": {"type": "object"},
                          "description": "edit_report (legacy): [{resultId,month: YYYY-MM,field: done|plan,text,sources:[{path,line,quote}]}]. Both report writes require date and report revision."},
                "fragments": {"type": "array", "items": {"type": "object"},
                              "description": "edit_brief: [{objectiveId, field: summary|escalation, text, sources, ...}]. Requires date and report revision."},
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
                "include_objectives": {"type": "boolean", "description": "For 'view': include objectives tree (default true on offset=0, false on later pages)."},
                "compact": compact_option("reduce plan and Gantt responses."),
                "max_chars": {"type": "integer", "minimum": 1000, "maximum": 40000, "description": "UTF-8 byte budget (default ~8800 B when compact=true)."},
                "parent_id": {"type": ["string", "null"]},
                "kind": {"type": "string", "enum": ["task", "key_result", "objective", "group", "project"]},
                "target_kind": {"type": "string", "enum": ["project", "key_result", "task"]},
                "row_id": {"type": "string"},
                "reason": {"type": ["string", "null"]},
                "resolution": {"type": "string", "enum": ["measured", "accepted_by_stakeholder", "cancelled"]},
                "date": {"type": "string"},
                "source": {"type": "object"},
                "owner_confirmed": {"type": "boolean", "default": False},
                "include_project": {"type": "boolean", "default": True},
                "include_tasks": {"type": "boolean", "default": True},
                "include_criteria": {"type": "boolean", "default": True},
                "force_project": {"type": "boolean", "default": False},
                "dry_run": {"type": "boolean", "default": False, "description": "Preview set_scope, set_parent, remove_task or close_with_cascade. For closing a plan use close_preview."},
                "cascade_revision": {"type": "string", "description": "Optional cascadeRevision from dry_run=true preview when applying close_with_cascade."},
                "title": {"type": "string"},
                "period": {"type": "string", "description": "Optional explicit plan period YYYY-Q[1-4] for action='create'."},
                "present": {"type": "boolean"},
                "pending": {"type": "boolean", "default": False},
                "include_standalone": {"type": "boolean", "default": False},
                "include_completed": {"type": "boolean", "default": False},
                "view": {"type": "string", "enum": ["projects", "plans", "unassigned"], "default": "projects"},
                "direction": {"type": "string"},
                "start": {"type": ["string", "null"],
                          "description": "set_outcome: planned start YYYY-MM-DD for a KR only. Omit to keep, null to clear. Other actions use a date filter."},
                "end": {"type": "string"},
                "revision": {"type": "string"},
                "token": {"type": "string", "description": "Feedback token or exact preview token to apply remove_task, set_scope or set_parent."},
                "actor": {"type": "string", "enum": ["ai", "manual"], "default": "ai"},
                "request_id": {"type": "string"},
                "match": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "offset": {"type": "integer", "minimum": 0},
                **plan_gantt_extra_properties(),
            },
            "required": ["action"],
        },
    }


def tool_task_manage() -> dict[str, Any]:
    return {
        "name": "task_manage",
        "description": (
            "Create tasks, schedule dates, link dependencies, preview forecasts, update readiness and edit Gantt rows. "
            "After a manual percentage, use readiness with actor=ai, kind=estimate, reason, event date, optional work_event_id, "
            "and sources (or source) of a work event on this task. No owner_confirmed. "
            "create requires title and writes immediately. For add_to_plan supply plan_id, task_id and revision "
            "from the TARGET plan, after checking existing membership. Stop on conflict. "
            "For dependency read id alone first, then include its revision and predecessor to add a link "
            "or also remove=true to drop it. Links apply to the shared task in every active plan. "
            "For schedule, send id, field and value without revision to preview. "
            "Use actor='ai' for start, baseline, forecast and scenario. For start and baseline cite dated sources. "
            "Scenarios with protectedTotal>0 are preview-only. To change a manual date (including a clear) via schedule, "
            "supply reason and owner_confirmed=true only after owner consent. Review plans and dependencies. "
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
                "cascade_revision": {"type": "string", "description": "Optional cascadeRevision from dry_run=true preview when applying close_with_cascade."},
                "project": {"type": "string"},
                "direction": {"type": "string"},
                "due": {"type": "string"},
                "field": {"type": "string", "description": "For schedule choose start (planned), baseline (original planned finish), due (agreed), forecast or completed. Use gantt_edit for text."},
                "correction": {"type": "boolean", "description": "schedule with field=due only. Correct a data entry mistake. Repeat with the same reason on apply."},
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
                "work_event_id": {"type": "string", "description": "Explicit Gantt work event ID selector for readiness."},
                "date_basis": {
                    "type": "object",
                    "description": "Explicit date basis {expression, anchor, source, relation?, span?} for schedule or gantt_edit.",
                },
                "reported_on": {"type": ["string", "null"], "description": "Explicit message date YYYY-MM-DD for gantt_edit latest entries."},
                "reported_basis": {"type": "object", "description": "Explicit date basis for reported_on in gantt_edit."},
                "entry_kind": {
                    "type": "string",
                    "enum": ["update", "outcome", "maintenance"],
                    "description": "Structured kind for gantt_edit latest entries.",
                },
                "owner_confirmed": {"type": "boolean", "default": False},
                "count": {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2},
                "entry_id": {"type": "string"},
                "accepted_manual_revision": {"type": "string"},
                "review_on": {"type": "string"},
                "candidates": {"type": "boolean", "default": False},
                "request_id": {"type": "string"},
                "match": {"type": "string"},
                "compact": compact_option("reduce task show/list/readiness responses."),
                "max_chars": {"type": "integer", "minimum": 1000, "maximum": 40000, "description": "UTF-8 byte budget (default ~8800 B when compact=true)."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "offset": {"type": "integer", "minimum": 0},
            },
            "required": ["action"],
        },
    }


def _progress_details() -> dict[str, Any]:
    return {"type": "string", "enum": ["work", "criteria", "calculation"],
            "description": "Progress only. calculation combines all levels. work or criteria returns one kind of KR link. Use offset=nextOffset."}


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
                        *OKR_MANAGE_EXTRA_ACTIONS,
                    ],
                },
                "id": {"type": "string"},
                "plan_id": {"type": "string"},
                "objective_id": {"type": "string"},
                "result_id": {"type": "string"},
                "task_id": {"type": "string"},
                "task_ids": {"type": "array", "items": {"type": "string"}},
                "compact": compact_option("reduce OKR board/show and analytics responses."),
                "max_chars": {"type": "integer", "minimum": 1000, "maximum": 40000},
                "project_id": {"type": "string"},
                "criterion_id": {"type": "string"},
                "direction": {"type": "string"},
                "as_of": {"type": "string", "description": "Optional cutoff date YYYY-MM-DD for board, progress, or show."},
                "start": {"type": "string"},
                "end": {"type": "string"},
                "title": {"type": "string"},
                "objective": {"type": "string"},
                "kind": {"type": "string"},
                "target_kind": {"type": "string", "enum": ["project", "key_result", "task"]},
                "resolution": {"type": "string", "enum": ["measured", "accepted_by_stakeholder", "cancelled"]},
                "reason": {"type": "string"},
                "owner_confirmed": {"type": "boolean", "default": False},
                "include_project": {"type": "boolean", "default": True},
                "include_tasks": {"type": "boolean", "default": True},
                "include_criteria": {"type": "boolean", "default": True},
                "force_project": {"type": "boolean", "default": False},
                "dry_run": {"type": "boolean", "default": False, "description": "Preview close_with_cascade or active plan link, unlink and weight."},
                "cascade_revision": {"type": "string", "description": "Optional cascadeRevision from dry_run=true preview when applying close_with_cascade."},
                "token": {"type": "string", "description": "For link, unlink and weight, repeat the preview inputs with this token and omit dry_run. Unlink removes only this KR edge."},
                "actor": {"type": "string", "enum": ["ai", "manual"], "default": "ai"},
                "present": {"type": "boolean"},
                "primary": {"type": "boolean", "default": False},
                "operator": {"type": "string", "enum": ["<=", ">=", "="]},
                "unit": {"type": "string"},
                "period": {"type": "string", "enum": ["point", "month", "quarter", "test", "check"]},
                "mode": {"type": "string", "enum": ["once", "every"]},
                "ratio": {"type": "boolean"},
                "target": {},
                "value": {"description": "Numeric value or strict JSON boolean (true/false) for boolean criteria."},
                "numerator": {},
                "denominator": {},
                "weight": {},
                "baseline": {"type": ["boolean", "object"]},
                "date": {"type": "string"},
                "source": {"type": "object"},
                "literal_span": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "minItems": 2,
                    "maxItems": 2,
                    "description": "Exact [start, end] codepoint span inside source.quote for measure or criterion_measure.",
                },
                "revision": {"type": "string"},
                "request_id": {"type": "string"},
                "view": {"type": "string", "enum": ["objectives", "results", "tasks", "gaps"]},
                "details": _progress_details(),
                "section": {"type": "string", "enum": ["tasks", "history", "criteria", "projects"]},
                "history": {"type": "string", "enum": ["measurements", "baselines", "targets", "resolutions"]},
                "match": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "offset": {"type": "integer", "minimum": 0},
                **okr_manage_extra_properties(),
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
            "Use task_show with id alone to read a task. Add plan_id and work_events=true together for its nested work. "
            "Use task_history with task_id and field='all' for separate due, forecast and completed histories. "
            "Compare eventDate with recordedAt and sources[].evidenceAt. Neither timestamp dates owner confirmation. "
            "Use field='start' or 'baseline' for Gantt dates, 'due' for agreed date changes. scheduleHistory excludes due. "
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
                        "report",
                        "metrics",
                        "outcomes",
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
                "plan_id": {"type": "string", "description": "On task_show for kind=task only use with work_events=true. Omit for the task card."},
                **_plan_list_options(),
                "snapshot_id": {"type": "string", "description": "Open a frozen report instead of a dated draft."},
                "legacy": {"type": "boolean", "default": False, "description": "Use legacy cells report instead of Delivery Report v2."},
                "metric_month": {"type": "string", "description": "Calendar month YYYY-MM for report or metrics."},
                "owner_key": {"type": "string", "description": "outcomes: choose objective/ID or result/ID. Omit to list. compact=false includes change history."},
                "project": {"type": "string", "description": "Legacy task_list alias. Prefer project_id."},
                "apply": {"type": "boolean", "const": False, "description": "task_scenario is preview-only."},
                "include_exclusions": {
                    "type": "boolean", "default": False,
                    "description": "summary only. Page distinct excludedWork and its exclusion kind/id/reason via offset.",
                },
                "project_id": {"type": "string"},
                "task_id": {"type": "string"},
                "field": {"type": "string", "enum": ["start", "baseline", "due", "forecast", "completed", "all"],
                          "description": "task_history only. Default due. Newest first per field. all groups due, forecast and completed. Request start and baseline separately."},
                "date": {"type": "string", "description": "report: YYYY-MM-DD. Use result_id to select one KR."},
                "as_of": {"type": "string", "description": "Cutoff date YYYY-MM-DD for view, report, metrics, or task_history field=all (ISO timestamp with UTC offset)."},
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
                "work_events": {"type": "boolean", "default": False, "description": "Nested work of a plan, group, objective, key_result or initiative task (supply plan_id)."},
                "include_archived": {"type": "boolean", "default": True},
                "include_standalone": {"type": "boolean", "default": False},
                "include_completed": {"type": "boolean", "default": False},
                "forecast": {"type": "string"},
                "review_on": {"type": "string"},
                "candidates": {"type": "boolean", "default": False},
                "compact": compact_option("reduce plan, Gantt, task and update responses. For paged suggestions and offplan use nextOffset across all lists."),
                "max_chars": {"type": "integer", "minimum": 1000, "maximum": 40000, "description": "UTF-8 byte budget for paged reads including project_gantt. Default 8800 for compact pages. Summary, task_history, metrics, outcomes and report also use 8800 in full mode."},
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
            "Read OKRs. For calculations use action='progress', details='calculation', plan_id or match=exact plan title. "
            "One view covers counts, weights, contributions, exclusions, criteria, evidence and unlinked tasks. "
            "Use at most one of objective_id and result_id. Separate closed snapshots from live data, readiness from achievement. "
            "Board/progress defaults to the sole active plan. Show takes a KR or objective ID, section='tasks' lists task "
            "and optional project IDs. Use unpackaged_activity for work outside KRs (optional start/end), "
            "work_suggestions for off-plan projects or extra initiatives."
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
                "as_of": {"type": "string", "description": "Optional cutoff date YYYY-MM-DD for board, progress, or show."},
                "start": {"type": "string"},
                "end": {"type": "string"},
                "view": {"type": "string", "enum": ["objectives", "results", "tasks", "gaps"]},
                "details": _progress_details(),
                "section": {"type": "string", "enum": ["tasks", "history", "criteria", "projects"]},
                "history": {"type": "string", "enum": ["measurements", "baselines", "targets", "resolutions"]},
                "compact": compact_option("reduce OKR board/show and analytics responses."),
                "max_chars": {"type": "integer", "minimum": 1000, "maximum": 40000, "description": "UTF-8 byte budget for progress details/work_suggestions/unpackaged_activity (default 8800 when compact=true)."},
                "match": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "offset": {"type": "integer", "minimum": 0},
            },
            "required": ["action"],
        },
    }


def tool_ops_undo() -> dict[str, Any]:
    return {
        "name": "ops_undo",
        "description": (
            "Preview or apply guarded undo (action='undo'), journal recovery (action='recover'), "
            "mismatched journal detach (action='detach'), or journal garbage collection (action='gc'). "
            "action='undo' is read-only preview by default; applying requires both apply_revision and request_id."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["undo", "recover", "detach", "gc"],
                    "default": "undo",
                },
                "op_id": {"type": "string", "description": "Operation ID for undo (or optional disambiguator for recover keep_current)."},
                "apply_revision": {"type": "string", "description": "Exact previewRevision from preview to apply undo or gc."},
                "request_id": {"type": "string", "description": "Required idempotency key when applying undo with apply_revision."},
                "apply": {"type": "boolean", "default": False, "description": "Apply safe recovery (recover) or archive mismatched journal (detach)."},
                "resolution": {"type": "string", "enum": ["keep_current"], "description": "Manual resolution for INCOMPLETE operations in recover."},
                "incident_id": {"type": "string", "description": "Incident ID required with resolution='keep_current'."},
                "preview_revision": {"type": "string", "description": "Preview revision required with resolution='keep_current'."},
                "keep_days": {"type": "integer", "minimum": 0, "description": "Retention window in days for gc (default 30)."},
                "keep_count": {"type": "integer", "minimum": 0, "description": "Minimum recent completed operations to retain for gc (default 200)."},
            },
        },
    }
