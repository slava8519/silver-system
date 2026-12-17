"""Shared Layer-0 structural contracts and literal types for Second Brain.

Layer 0 module: pure stdlib typing definitions with zero internal second_brain imports.
"""

from __future__ import annotations

from typing import Any, Literal, TypedDict, cast


Resolution = Literal["measured", "accepted_by_stakeholder", "cancelled"]
PrivacyMode = Literal["shared", "personal"]
HistoryMode = Literal["exclude", "include", "only"]
SearchScope = Literal[
    "direction",
    "project",
    "note",
    "unmanaged",
    "person",
    "team",
    "task",
    "plan",
    "objective",
    "okr",
    "report",
    "inbox",
    "original",
    "project_history",
    "direction_history",
]


RESOLUTIONS = ("measured", "accepted_by_stakeholder", "cancelled")
PERSON_STATUSES = ("active", "inactive")
TEAM_STATUSES = ("active", "archived")
GROUP_KINDS = ("company", "division", "department", "team", "group")


def validate_resolution(value: object) -> Resolution | None:
    if value is None:
        return None
    if not isinstance(value, str) or value not in RESOLUTIONS:
        raise ValueError("Выберите статус закрытия: measured, accepted_by_stakeholder или cancelled.")
    return cast(Resolution, value)


def validate_group_kind(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or value not in GROUP_KINDS:
        raise ValueError("Выберите тип подразделения: company, division, department, team или group.")
    return value


def validate_team_status(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or value not in TEAM_STATUSES:
        raise ValueError("Выберите статус подразделения: active или archived.")
    return value


def validate_person_status(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or value not in PERSON_STATUSES:
        raise ValueError("Выберите статус человека: active или inactive.")
    return value


def _one_line_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value.splitlines() == [value] and "\0" not in value


def validate_contacts(value: object) -> str | list[str] | dict[str, str] | None:
    if value is None:
        return None
    if isinstance(value, str):
        if not value.strip():
            return None
        if not _one_line_text(value):
            raise ValueError("Контакт должен быть одной непустой строкой.")
        return value.strip()
    if isinstance(value, list):
        cleaned = []
        for item in value:
            if not _one_line_text(item):
                raise ValueError("Каждый элемент contacts должен быть одной непустой строкой.")
            cleaned.append(item.strip())
        return cleaned or None
    if isinstance(value, dict):
        cleaned_map: dict[str, str] = {}
        for k, v in value.items():
            if not _one_line_text(k) or not _one_line_text(v):
                raise ValueError("Ключи и значения contacts должны быть непустыми строками.")
            cleaned_map[k.strip()] = v.strip()
        return cleaned_map or None
    raise ValueError("Поле contacts должно быть строкой, списком строк или словарём контактов.")


class _SearchHitBase(TypedDict):
    path: str
    title: str
    start: int
    end: int
    text: str


class LegacySearchHit(_SearchHitBase):
    id: str


class SearchHit(_SearchHitBase):
    id: str | None
    type: str
    direction: str | None
    score: float


class CitationLine(TypedDict):
    n: int
    text: str


class _UnlinkedCitationRequired(TypedDict):
    path: str
    start: int
    end: int
    lines: list[CitationLine]


class UnlinkedCitation(_UnlinkedCitationRequired, total=False):
    section: str
    id: str
    archivePlan: str
    evidence: dict[str, Any]
    evidenceHref: str


class Citation(UnlinkedCitation):
    ref: str
    href: str


class _EvidenceRefRequired(TypedDict):
    path: str
    line: int
    id: str
    ref: str
    quote: str


class EvidenceRef(_EvidenceRefRequired, total=False):
    section: str
    archivePlan: str
    href: str
    sectionState: Literal["legacy"]
    unavailable: bool


class _RecordRequired(TypedDict):
    id: str
    type: str
    schema_version: int
    title: str
    aliases: list[str]
    direction: str | None
    field_lines: dict[str, int]
    body_start: int
    body: str
    revision: str
    _path: str


class Record(_RecordRequired, total=False):
    creation_hash: str
    raw: str
    md_revision: str
    path: str
    status: str
    due: str
    next_step: str
    archivePlan: str
    evidence: dict[str, Any]
    brain_cycle_snapshot: str
    _closed_snapshot: dict[str, Any]
    group_key: str
    role: str
    focus: str
    external_id: str
    contacts: str | list[str] | dict[str, str]
    group_kind: str
    plan_id: str
    objective: str
    objective_id: str
    unit: str | None
    target: str | None


class DirectionRecord(Record, total=False):
    pass


class ProjectRecord(Record, total=False):
    project_start: str
    resolution: Resolution
    owner: str


class TaskRecord(Record, total=False):
    project: str
    task_kind: Literal["task", "milestone"]
    start: str
    baseline: str
    forecast: str
    completed: str
    gantt_reviewed: str
    resolution: Resolution


class _StateDocumentRequired(TypedDict):
    schema_version: int
    kind: str
    id: str


class StateDocument(_StateDocumentRequired, total=False):
    members: list[dict[str, Any]]
    parents: dict[str, str]
    metricBindings: list[dict[str, Any]]
    ganttReports: dict[str, Any]
    outcomeHistory: dict[str, list[dict[str, Any]]]
    scopeHistory: list[dict[str, Any]]
    includedProjects: list[dict[str, Any]]
    projectChanges: list[dict[str, Any]]
    closedSnapshot: dict[str, Any]
    contextProjects: list[dict[str, Any]]
    weights: dict[str, dict[str, str]]
    measurements: list[dict[str, Any]]
    criteriaEvents: list[dict[str, Any]]
    linksHistory: list[dict[str, Any]]
    wordingHistory: list[dict[str, Any]]
    readiness: list[dict[str, Any]]
    resolution: dict[str, Any]
    scheduleHistory: list[dict[str, Any]]
    dueHistory: list[dict[str, Any]]
    dependencyHistory: list[dict[str, Any]]
    predecessors: list[dict[str, Any]]
    ganttEntries: dict[str, Any]
    ganttHistory: list[dict[str, Any]]
    entries: dict[str, dict[str, Any]]
    briefHistory: list[dict[str, Any]]
    refreshState: dict[str, Any]
    appliedInboxEvents: dict[str, dict[str, Any]]
    historyArchives: list[dict[str, Any]]
    facts: dict[str, Any] | list[str]
    manager: dict[str, str] | None
    summary: str | None
    parent: dict[str, Any] | None
    groupKind: str | None
    status: str | None
    externalId: str | None
    leads: list[dict[str, Any]]
    history: list[dict[str, Any]]
    owner: dict[str, str] | None
    team: dict[str, str] | None
    sources: list[dict[str, Any]]
    events: list[dict[str, Any]]
    participants: list[str]
    remaining: list[dict[str, Any]] | None
    archivePath: str
    origin: dict[str, Any]


class _PlanRowRequired(TypedDict):
    id: str
    type: str
    title: str | None
    path: str | None
    project: str | None
    kind: Literal["task", "milestone"] | None
    direction: str | None
    start: str | None
    startLine: int | None
    due: str | None
    dueLine: int | None
    forecast: str | None
    forecastLine: int | None
    completed: str | None
    completedLine: int | None


class PlanRow(_PlanRowRequired, total=False):
    dueChanges: list[dict[str, Any]]
    previousDue: str
    dueChangedOn: str | None
    dueReason: str | None
    dueCorrection: bool
    revision: str | None
    status: str
    statusLine: int
    baseline: str
    baselineLine: int
    resolutionStatus: Resolution
    resolution: dict[str, Any]
    readiness: dict[str, Any] | None
    missing: bool
    parentId: str
    projectTitle: str | None
    directionTitle: str | None
    snapshotLine: int
    exclusion: dict[str, Any]
    excludedFromCalculation: bool
