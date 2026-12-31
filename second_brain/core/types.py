"""Shared Layer-0 structural contracts and literal types for Second Brain.

Layer 0 module: pure stdlib typing definitions with zero internal second_brain imports.
"""

from __future__ import annotations

import json
import re
from typing import Any, Literal, Mapping, TypedDict, cast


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
TASK_SCALARS = ("project", "task_kind", "start", "baseline", "forecast", "completed", "gantt_reviewed", "resolution")
CYCLE_SEAL = "brain_cycle_snapshot"
PLAN_PERIOD_FIELD = "period"
PLAN_STATUS_FIELD = "status"
PLAN_START_FIELD = "start"
PLAN_END_FIELD = "end"
PLAN_SCALARS: tuple[str, ...] = (
    CYCLE_SEAL,
    PLAN_PERIOD_FIELD,
    PLAN_STATUS_FIELD,
    PLAN_START_FIELD,
    PLAN_END_FIELD,
)
KR_FIELDS = ("objective", "objective_id", "unit", "target")
OBJECTIVE_FIELDS: tuple[str, ...] = ("plan_id",)
GANTT_GROUP_FIELDS: tuple[str, ...] = ("plan_id", "group_key")
REPORT_ISSUE_FIELDS: tuple[str, ...] = (
    "template_id", "template_version", "template_revision", "series_id", "period_start",
    "period_end", "created_at", "as_of", "release_date", "editorial_status", "finalized_at",
    "finalized_unavailable", "finalized_hash", "publication_status", "draft", "source_path",
    "published_source", "draft_attempt", "draft_write_hash", "evidence_hash",
)
WEEKLY_REPORT_FIELDS: tuple[str, ...] = ("plan_id", "period_start", "period_end", "timezone")
WEEKLY_REVIEW_FIELDS: tuple[str, ...] = (*WEEKLY_REPORT_FIELDS, "closed_at")

ReasonCode = Literal[
    "revision_conflict",
    "rule_conflict",
    "invalid_quote",
    "unconfirmed_date",
    "invalid_target_link",
    "invalid_value",
    "source_restricted",
    "source_pending",
    "ambiguous_target",
    "storage_error",
    "archive_failed",
]
REASON_CODES: tuple[str, ...] = (
    "revision_conflict",
    "rule_conflict",
    "invalid_quote",
    "unconfirmed_date",
    "invalid_target_link",
    "invalid_value",
    "source_restricted",
    "source_pending",
    "ambiguous_target",
    "storage_error",
    "archive_failed",
)
RETRYABLE_REASON_CODES: frozenset[str] = frozenset({
    "revision_conflict",
    "rule_conflict",
    "invalid_quote",
    "unconfirmed_date",
    "invalid_target_link",
    "invalid_value",
    "source_pending",
})
TERMINAL_TECH_REASON_CODES: frozenset[str] = frozenset({
    "source_restricted",
    "ambiguous_target",
    "storage_error",
})

TriageKind = Literal["technical", "owner_question"]
TRIAGE_KINDS: tuple[str, ...] = ("technical", "owner_question")

StatusGroup = Literal["active", "done", "cancelled", "on_hold", "planned", "unknown"]
STATUS_GROUPS: tuple[str, ...] = ("active", "done", "cancelled", "on_hold", "planned", "unknown")
CANONICAL_PROJECT_STATUSES: tuple[str, ...] = ("active", "planned", "on_hold", "done", "cancelled")

TerminalKind = Literal["cancelled", "completion", "finished", "closed"]


class _TerminalStateRequired(TypedDict):
    kind: TerminalKind
    source: Literal["resolution", "completed", "status"]
    text: str


class TerminalState(_TerminalStateRequired, total=False):
    rawStatus: str


_PROJECT_STATUS_MAP: dict[str, StatusGroup] = {
    **{k: "active" for k in (
        "active", "in_progress", "open",
        "в работе", "в процессе", "открыт", "активный", "активен", "активна", "активно",
    )},
    **{k: "planned" for k in (
        "planned", "idea", "draft", "backlog", "proposed",
        "идея", "планируется", "в планах", "черновик", "бэклог",
    )},
    **{k: "on_hold" for k in (
        "on_hold", "hold", "paused", "pause", "frozen", "deferred", "postponed", "blocked",
        "на паузе", "пауза", "заморожен", "заморожена", "заморожено", "заморожены",
        "приостановлен", "приостановлена", "приостановлено",
        "отложен", "отложена", "отложено",
        "заблокирован", "заблокирована", "заблокировано", "на удержании",
    )},
    **{k: "done" for k in (
        "done", "completed", "complete", "finished", "closed", "archived",
        "завершен", "завершена", "завершено", "завершены",
        "закрыт", "закрыта", "закрыто", "закрыты",
        "выполнен", "выполнена", "выполнено", "выполнены",
        "сдан", "сдана", "сдано", "в архиве", "архив",
        "принят", "принята", "принято",
    )},
    **{k: "cancelled" for k in (
        "cancelled", "canceled", "отменен", "отменена", "отменено", "отменены", "отмена",
    )},
}

_TASK_FINISHED_STATUSES = frozenset({
    "done", "completed", "complete", "finished",
    "готово", "завершено", "завершен", "завершена", "выполнено", "выполнен", "выполнена",
})
_TASK_CLOSED_STATUSES = frozenset({"closed", "закрыто", "закрыт", "закрыта"})
_TASK_CANCELLED_STATUSES = frozenset({"canceled", "cancelled", "отмена", "отменено", "отменен", "отменена"})


def project_status_group(value: object) -> StatusGroup:
    """Classify a project status into a canonical lifecycle bucket without regex heuristics."""
    if not isinstance(value, str):
        return "active"
    text = value.strip().casefold().replace("ё", "е")
    if not text:
        return "active"
    if text.isascii():
        text = text.replace("-", "_").replace(" ", "_")
    return _PROJECT_STATUS_MAP.get(text, "unknown")


def is_closed_project_status(value: object) -> bool:
    return project_status_group(value) in ("done", "cancelled")


def task_terminal_state(record: Mapping[str, Any]) -> TerminalState | None:
    """Resolve terminal task state from explicit resolution, completion, or exact canonical/legacy status."""
    resolution = record.get("resolutionStatus")
    if resolution is None:
        raw_res = record.get("resolution")
        resolution = raw_res.get("status") if isinstance(raw_res, Mapping) else raw_res
    if resolution == "cancelled":
        return {"kind": "cancelled", "source": "resolution", "text": "Отменено (вне расчёта ОКР)"}
    if record.get("completed"):
        return {"kind": "completion", "source": "completed", "text": "Завершено"}
    if resolution == "accepted_by_stakeholder":
        return {"kind": "finished", "source": "resolution", "text": "Принято заказчиком (100% в ОКР)"}
    raw_status = record.get("status")
    raw = raw_status.strip() if isinstance(raw_status, str) else str(raw_status or "").strip()
    if not raw:
        return None
    key = raw.casefold().replace("ё", "е")
    if key in _TASK_FINISHED_STATUSES:
        return {"kind": "finished", "source": "status", "text": f"Статус в карточке · {raw}", "rawStatus": raw}
    if key in _TASK_CLOSED_STATUSES:
        return {"kind": "closed", "source": "status", "text": f"Статус в карточке · {raw}", "rawStatus": raw}
    if key in _TASK_CANCELLED_STATUSES:
        return {"kind": "cancelled", "source": "status", "text": f"Статус в карточке · {raw}", "rawStatus": raw}
    return None


def task_is_inactive(record: Mapping[str, Any]) -> bool:
    return task_terminal_state(record) is not None


LiteralSpan = list[int]


class _DateBasisRequired(TypedDict):
    expression: str
    anchor: str
    source: Literal["owner", "original", "card", "note", "rule", "inbox"]


class DateBasis(_DateBasisRequired, total=False):
    relation: Literal["exact", "after", "before", "next", "last", "on_or_after"]
    span: LiteralSpan


def validate_literal_span(quote: str, span: object) -> tuple[int, int]:
    """Validate a 2-element [start, end] codepoint span inside quote."""
    if not isinstance(quote, str):
        raise ValueError("Укажите строковую цитату для literal_span.")
    if not isinstance(span, (list, tuple)) or len(span) != 2:
        raise ValueError("Для literal_span укажите пару целых индексов [start, end].")
    start, end = span
    if type(start) is not int or type(end) is not int:
        raise ValueError("Индексы literal_span должны быть целыми числами.")
    if start < 0 or end <= start or end > len(quote):
        raise ValueError("Индексы literal_span выходят за границы цитаты.")
    return start, end


class StructuredStepErrorMixin(ValueError):
    """Shared initializer for Inbox step errors carrying a closed ReasonCode."""

    def __init__(
        self,
        message: str,
        *,
        reason_code: ReasonCode,
        mask_reason: bool = False,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        if reason_code not in REASON_CODES:
            raise ValueError(f"Unsupported reason_code: {reason_code!r}")
        super().__init__(message)
        self.reason_code: ReasonCode = reason_code
        self.mask_reason: bool = mask_reason
        self.details: dict[str, Any] | None = dict(details) if details else None


class IntakeStepError(StructuredStepErrorMixin, ValueError):
    """Structured Inbox step failure carrying a closed ReasonCode."""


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


class _ReadinessRowRequired(TypedDict):
    value: str
    date: str
    kind: Literal["fact", "estimate"]
    actor: Literal["ai", "manual"]
    ownerConfirmed: bool
    reason: str | None
    source: EvidenceRef | None


class ReadinessRow(_ReadinessRowRequired, total=False):
    sources: list[EvidenceRef]
    workEventId: str
    count: list[int]
    origin: str
    recordedAt: str
    line: int


ReadinessStateRow = ReadinessRow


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
    period: str
    start: str
    end: str
    period_start: str
    period_end: str
    timezone: str
    closed_at: str


class DirectionRecord(Record, total=False):
    pass


class ProjectRecord(Record, total=False):
    project_start: str
    resolution: Resolution
    owner: str


class TaskRecord(Record, total=False):
    project: str
    task_kind: Literal["task", "milestone"]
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
    resultTransfers: list[dict[str, Any]]
    membershipHistory: list[dict[str, Any]]
    scopeHistory: list[dict[str, Any]]
    includedProjects: list[dict[str, Any]]
    projectChanges: list[dict[str, Any]]
    closedSnapshot: dict[str, Any]
    baselineComposition: dict[str, Any]
    planOrder: dict[str, Any]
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
    linkedFacts: dict[str, dict[str, str]]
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
    statusGroup: StatusGroup
    statusLine: int
    terminalState: TerminalState | None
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


def parse_scalar(value: str) -> str:
    """Read simple YAML strings used for the record's own fields."""
    value = value.strip()
    if value.startswith('"'):
        parsed, pos = json.JSONDecoder().raw_decode(value)
        if not value[pos:].strip() or value[pos:].lstrip().startswith("#"):
            return str(parsed)
        raise ValueError(f"Некорректное строковое поле: {value}")
    if value.startswith("'"):
        match = re.fullmatch(r"'((?:[^']|'')*)'(?:\s+#.*)?", value)
        if not match:
            raise ValueError(f"Некорректное строковое поле: {value}")
        return match[1].replace("''", "'")
    return re.split(r"\s+#", value, maxsplit=1)[0].strip()


def parse_aliases(value: str) -> list[str]:
    """Accept a flat YAML flow sequence of strings; block lists are read below."""
    if (not value.strip() or value.lstrip().startswith("#")
            or re.fullmatch(r"\s*(?:null|~)(?:\s+#.*)?\s*", value, re.I)):
        return []
    sequence = re.fullmatch(r"\s*\[(.*)\]\s*(?:#.*)?", value)
    if not sequence:
        raise ValueError(f"Ожидался список aliases: {value}")
    items = sequence[1].strip()
    aliases = []
    while items:
        item = re.match(r'''("(?:\\.|[^"\\])*"|'(?:''|[^'])*'|[^,'"[\]]+)\s*(,|$)''', items)
        if not item:
            raise ValueError(f"Некорректный алиас: {items}")
        aliases.append(parse_scalar(item[1]))
        items = items[item.end():].lstrip()
    return aliases


def parse_contacts_inline(value: str) -> str | list[str] | dict[str, str] | None:
    """Parse an inline YAML contacts field: scalar string, flow list, flow dict, or empty."""
    stripped = value.strip()
    if (not stripped or stripped.startswith("#")
            or re.fullmatch(r"(?:null|~)(?:\s+#.*)?", stripped, re.I)):
        return None
    if stripped.startswith("["):
        return parse_aliases(value) or None
    if stripped.startswith("{"):
        text = re.sub(r"\s+#[^\"']*$", "", stripped)
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return validate_contacts(parsed)
        except ValueError:
            pass
        inner = re.fullmatch(r"\{(.*)\}", text)
        if not inner:
            raise ValueError(f"Некорректный словарь contacts: {value}")
        body = inner[1].strip()
        if not body:
            return None
        mapping = {}
        while body:
            pair = re.match(
                r'''("(?:\\.|[^"\\])*"|'(?:''|[^'])*'|[^:,{}\s]+)\s*:\s*("(?:\\.|[^"\\])*"|'(?:''|[^'])*'|[^,{}]+?)\s*(,|$)''',
                body,
            )
            if not pair:
                raise ValueError(f"Некорректный словарь contacts: {value}")
            mapping[parse_scalar(pair[1])] = parse_scalar(pair[2])
            body = body[pair.end():].lstrip()
        return validate_contacts(mapping)
    scalar = parse_scalar(value)
    return validate_contacts(scalar)
