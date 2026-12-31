"""Canonical registry of managed vault record kinds, optional YAML scalars, and folder scopes."""

from __future__ import annotations

from ..core import storage, types
from ..okr import api as okr_api
from ..planning import api as planning_api
from ..reports import api as reports_api

WEEKLY_REVIEW_FIELDS: tuple[str, ...] = (*storage.WEEKLY_REPORT_FIELDS, "closed_at")

RECORD_FOLDERS: tuple[str, ...] = (
    *storage.KINDS.values(),
    "Tasks",
    "Plans",
    "People",
    "Reports",
    reports_api.TEMPLATES,
    reports_api.SERIES,
)

NON_PEOPLE_RECORD_FOLDERS: tuple[str, ...] = (
    *storage.KINDS.values(),
    "Tasks",
    "Plans",
    "Reports",
    reports_api.SERIES,
    reports_api.TEMPLATES,
)

RECORD_OPTIONAL_SCALARS: dict[str, tuple[str, ...]] = {
    **dict.fromkeys(storage.KINDS, ()),
    "person": (*storage.PERSON_OPTIONAL_SCALARS, "contacts"),
    "team": storage.TEAM_OPTIONAL_SCALARS,
    "task": planning_api.TASK_SCALARS,
    "plan": types.PLAN_SCALARS,
    "objective": types.OBJECTIVE_FIELDS,
    "key_result": okr_api.KR_FIELDS,
    "gantt_group": planning_api.GROUP_FIELDS,
    "report_issue": reports_api.ISSUE_FIELDS,
    "report_series": reports_api.SERIES_FIELDS,
    "weekly_review": WEEKLY_REVIEW_FIELDS,
    "report_template": reports_api.TEMPLATE_FIELDS,
}

RECORD_SCOPES: dict[str, tuple[str, ...]] = {
    **dict.fromkeys(storage.KINDS, tuple(storage.KINDS.values())),
    "task": ("Tasks",),
    "plan": ("Plans",),
    "person": ("People",),
    "team": ("People",),
    "key_result": ("Plans/OKR",),
    "objective": ("Plans/OKR",),
    "gantt_group": (planning_api.GROUP_FOLDER,),
    "weekly_review": ("Reports",),
    "report_issue": ("Reports",),
    "report_series": (reports_api.SERIES,),
    "report_template": (reports_api.TEMPLATES,),
}

NON_PEOPLE_RECORD_TYPES: frozenset[str] = frozenset(
    kind for kind in RECORD_SCOPES if kind not in ("person", "team")
)

ARCHIVE_SCOPES: dict[str, tuple[str, ...]] = {
    kind: tuple(f"Archive/{folder}" for folder in folders)
    for kind, folders in RECORD_SCOPES.items()
    if kind != "report_template"
}
