"""Extended MCP schema actions and properties for P0 plan and OKR lifecycle tools."""

from __future__ import annotations

from typing import Any

PLAN_GANTT_EXTRA_ACTIONS: tuple[str, ...] = (
    "activate",
    "rename",
    "delete",
    "carryover",
)

OKR_MANAGE_EXTRA_ACTIONS: tuple[str, ...] = (
    "delete",
    "move_kr",
    "criterion_rename",
    "criterion_delete",
    "reorder",
    "set_weights",
)


def plan_gantt_extra_properties() -> dict[str, Any]:
    return {
        "as_of": {
            "type": "string",
            "description": "Optional activation date YYYY-MM-DD for action='activate'.",
        },
        "sync_filename": {
            "type": "boolean",
            "default": False,
            "description": "For action='rename', also rename the plan .md file and rewrite links.",
        },
        "archive": {
            "type": "boolean",
            "default": False,
            "description": "For action='delete', move card(s) to Archive/ instead of permanent deletion.",
        },
        "preview": {
            "type": "boolean",
            "default": False,
            "description": "Preview rename, delete, or carryover without writing and receive a confirmation token.",
        },
        "source_plan_id": {
            "type": "string",
            "description": "Source active or closed plan ID for action='carryover' (id and plan_id are also accepted).",
        },
        "selection": {
            "type": "array",
            "description": "Optional [{objectiveId, carryObjectiveTitle?, results: [{resultId, carryTitle?, mode: 'keep'|'new_kr', taskIds?: [...]}]}] for action='carryover'.",
            "items": {
                "type": "object",
                "properties": {
                    "objectiveId": {"type": "string"},
                    "carryObjectiveTitle": {"type": "string"},
                    "results": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "resultId": {"type": "string"},
                                "carryTitle": {"type": "string"},
                                "mode": {"type": "string", "enum": ["keep", "new_kr"]},
                                "taskIds": {"type": "array", "items": {"type": "string"}},
                            },
                            "required": ["resultId"],
                        },
                    },
                },
                "required": ["objectiveId"],
            },
        },
        "exclude_task_statuses": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Optional task statuses excluded from carryover (defaults to ['completed', 'cancelled', 'archived']).",
        },
    }


def okr_manage_extra_properties() -> dict[str, Any]:
    return {
        "sync_filename": {
            "type": "boolean",
            "default": False,
            "description": "For action='rename' on draft Plans/OKR/*.md cards, also sync filename and links.",
        },
        "target_objective_id": {
            "type": "string",
            "description": "Destination objective ID within the same open plan for action='move_kr'.",
        },
        "allow_direction_change": {
            "type": "boolean",
            "default": False,
            "description": "Allow moving a KR to an objective in a different direction.",
        },
        "index": {
            "type": "integer",
            "minimum": 0,
            "description": "Optional 0-based position inside the destination objective for action='move_kr'.",
        },
        "cascade_results": {
            "type": "boolean",
            "default": False,
            "description": "For action='delete' on a draft objective, cascade-delete draft KRs while keeping Tasks.",
        },
        "reassign_to": {
            "type": "string",
            "description": "For action='delete' on a draft objective, move its child KRs to this objective ID.",
        },
        "archive": {
            "type": "boolean",
            "default": False,
            "description": "For action='delete', move card(s) to Archive/ instead of permanent deletion.",
        },
        "short_label": {
            "type": ["string", "null"],
            "maxLength": 80,
            "description": "Optional Gantt short label for criterion_add, criterion_target, or criterion_rename (null/empty clears).",
        },
        "kr_kind": {
            "type": "string",
            "enum": ["deadline", "monthly_metric", "quarterly_metric"],
            "description": "KR kind for action='create_kr'.",
        },
        "context_project_id": {
            "type": "string",
            "description": "Optional context project ID for action='create_kr'.",
        },
        "outcome": {
            "type": "object",
            "description": "Optional outcome object {mode, start, due, dueMonth, dueQuarter, reason, ownerConfirmed, sources} for action='create_kr'.",
        },
        "criteria": {
            "type": "array",
            "items": {"type": "object"},
            "description": "Optional list of criterion definitions for action='create_kr'.",
        },
        "objective_order": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Ordered objective IDs for action='reorder'.",
        },
        "result_order": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Ordered KR IDs inside objective_id for action='reorder'.",
        },
        "scope": {
            "type": "string",
            "enum": ["objective", "key_result"],
            "description": "Weight allocation scope for action='set_weights'.",
        },
        "owner_id": {
            "type": "string",
            "description": "Objective or KR ID owning the weight allocation for action='set_weights'.",
        },
        "items": {
            "type": "array",
            "items": {"type": "object"},
            "description": "List of {id, weight} entries for action='set_weights'.",
        },
        "allow_partial": {
            "type": "boolean",
            "default": False,
            "description": "Allow weight sum <= 1.0 in draft for action='set_weights'.",
        },
        "as_of": {
            "type": "string",
            "description": "Optional cutoff date YYYY-MM-DD for board, progress, or show.",
        },
        "month_targets": {
            "type": "object",
            "additionalProperties": {"type": ["string", "number"]},
            "description": "Per-month target overrides {YYYY-MM: value} for monthly numeric criteria.",
        },
        "monthly_targets": {
            "type": "object",
            "additionalProperties": {"type": ["string", "number"]},
            "description": "Alias for month_targets.",
        },
        "clear_month_targets": {
            "type": "boolean",
            "default": False,
            "description": "Clear all monthly target overrides on action='criterion_target'.",
        },
        "proportional": {
            "type": "boolean",
            "description": "Enable linear proportional scoring on numeric criteria.",
        },
        "display_note": {
            "type": ["string", "null"],
            "maxLength": 60,
            "description": "Optional single-line context note (<= 60 chars) for measure or criterion_measure.",
        },
        "preview": {
            "type": "boolean",
            "default": False,
            "description": "Preview delete, move_kr, set_weights, or criterion_delete without writing and receive a token.",
        },
    }
