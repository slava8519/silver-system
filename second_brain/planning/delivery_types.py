"""TypedDict contracts for Delivery Report v2 and Gantt report projections."""

from __future__ import annotations

from typing import Any, TypedDict


class ReportSourceRef(TypedDict, total=False):
    id: str
    path: str
    line: int
    kind: str
    ref: str
    quote: str
    href: str
    section: str
    archivePlan: str
    unavailable: bool


class PlacementInfo(TypedDict):
    deliveryMonth: str | None
    deliveryStatus: str


class WorkSummary(TypedDict):
    workReadiness: str | None
    workEstimated: bool
    planned: bool


class _DeliveryCompositionRequired(TypedDict):
    originalCount: int
    activeCount: int


class DeliveryComposition(_DeliveryCompositionRequired, total=False):
    addedCount: int
    removedCount: int


class _OutcomeSnapshotBase(TypedDict, total=False):
    due: str | None
    dueMonth: str | None
    dueQuarter: str | None
    proposedMonth: str | None
    start: str | None
    completed: str | None
    confirmedOnTime: bool
    dueChangedOn: str | None
    changedOn: str | None
    mode: str
    actor: str
    proposalReason: str
    proposalUnavailable: bool
    proposalSources: list[dict[str, Any]]
    sources: list[dict[str, Any]]
    customerDecision: dict[str, Any]
    history: list[dict[str, Any]]
    evidenceUnavailable: bool


class OutcomeSnapshot(_OutcomeSnapshotBase, total=False):
    pass


class _DeliveryDecisionRequired(TypedDict):
    objectiveId: str
    title: str
    customerDecision: bool
    changedOn: str
    sources: list[dict[str, Any]]


class DeliveryDecision(_DeliveryDecisionRequired, total=False):
    resultId: str
    taskId: str
    resultIds: list[str]
    sourcePlanId: str
    targetPlanId: str
    targetObjectiveId: str
    from_: str
    reason: str | None
    evidenceUnavailable: bool


class _DeliveryMetricReadingRequired(TypedDict):
    date: str
    value: Any


class DeliveryMetricReading(_DeliveryMetricReadingRequired, total=False):
    source: dict[str, Any]
    sources: list[dict[str, Any]]
    displayNote: str | None
    numerator: int
    denominator: int


class _DeliveryMetricResolutionRequired(TypedDict):
    status: str


class DeliveryMetricResolution(_DeliveryMetricResolutionRequired, total=False):
    date: str
    source: dict[str, Any]


class _DeliveryMetricRequired(TypedDict):
    id: str
    resultId: str
    title: str
    kind: str
    history: list[dict[str, Any]]


class DeliveryMetric(_DeliveryMetricRequired, total=False):
    objectiveId: str
    ownerKey: str
    primary: bool
    shortLabel: str
    unit: str | None
    operator: str | None
    target: Any
    met: bool | None
    confirmedMet: bool | None
    confirmedWindow: str | None
    status: str
    window: str
    period: str
    mode: str
    ratio: Any
    definition: str
    measurement: DeliveryMetricReading | None
    baseline: dict[str, Any] | None
    resolution: DeliveryMetricResolution
    acceptedOn: str
    previous: dict[str, Any]
    confirmation: list[dict[str, Any]]
    points: list[dict[str, Any]]
    proportional: bool
    trend: list[dict[str, Any]]
    weight: str | float | None


class _GoalFragmentRequired(TypedDict):
    text: str | None
    status: str
    manual: bool
    sources: list[dict[str, Any]]


class GoalFragment(_GoalFragmentRequired, total=False):
    asOf: str
    changedAt: str
    resultId: str
    actor: str
    blocked: str
    action: str
    historyTotal: int


class _DeliveryResultRequired(TypedDict):
    id: str
    title: str
    deliveryMonth: str | None
    deliveryStatus: str
    metrics: list[DeliveryMetric]
    briefBasis: str


class DeliveryResult(_DeliveryResultRequired, total=False):
    workReadiness: str | None
    workEstimated: bool
    planned: bool
    readiness: str | None
    readinessBasis: str | None
    hasEstimates: bool | None
    awaitingAcceptance: bool | None
    outcome: OutcomeSnapshot
    krKind: str
    layoutBand: str
    weight: str | float | None
    monthSeries: list[dict[str, Any]] | None
    closedMonths: dict[str, Any] | None
    quarterMetrics: list[DeliveryMetric]


class _DeliveryGoalRequired(TypedDict):
    id: str
    title: str
    results: list[DeliveryResult]
    metrics: list[DeliveryMetric]
    composition: DeliveryComposition


class DeliveryGoal(_DeliveryGoalRequired, total=False):
    workReadiness: str | None
    workEstimated: bool
    planned: bool
    readiness: str | None
    readinessBasis: str | None
    hasEstimates: bool | None
    awaitingAcceptance: bool | None
    outcome: OutcomeSnapshot
    krKind: str
    layoutBand: str
    weight: str | float | None
    monthSeries: list[dict[str, Any]] | None
    closedMonths: dict[str, Any] | None
    quarterMetrics: list[DeliveryMetric]
    summary: GoalFragment
    escalation: GoalFragment
    status: str


class ReportSnapshotMeta(TypedDict):
    id: str
    asOf: str
    createdAt: str
    path: str


class _DeliveryReportContentRequired(TypedDict):
    formatVersion: int
    id: str
    title: str
    asOf: str
    months: list[str]
    objectives: list[DeliveryGoal]
    metricMonth: str
    transfers: list[dict[str, Any]]
    decisions: list[dict[str, Any]]
    readinessAsOf: str
    readOnly: bool
    snapshotId: str | None
    planRevision: str


class DeliveryReportContent(_DeliveryReportContentRequired, total=False):
    hasLegacyEdits: bool
    revision: str
    snapshots: list[ReportSnapshotMeta]
    period: str
    status: str
    start: str
    end: str


class _ReportCellPartRequired(TypedDict):
    text: str
    edited: bool
    manual: bool
    sources: list[ReportSourceRef]


class ReportCellPart(_ReportCellPartRequired, total=False):
    editedAsOf: str


class _ReportCellRequired(TypedDict):
    month: str
    done: ReportCellPart | None
    plan: ReportCellPart | None


class ReportCell(_ReportCellRequired, total=False):
    ongoing: list[dict[str, Any]]
    moves: list[dict[str, Any]]


class ReportDraftChange(TypedDict):
    resultId: str
    month: str
    field: str
    text: str | None
    sources: list[ReportSourceRef]
    actor: str
    asOf: str
    changedAt: str


class ReportSnapshotEntry(TypedDict):
    id: str
    path: str
    asOf: str
    createdAt: str
    sha256: str
    data: dict[str, Any]
    revision: str


class _ReportStateRequired(TypedDict):
    changes: list[ReportDraftChange]
    snapshots: list[ReportSnapshotEntry]


class ReportState(_ReportStateRequired, total=False):
    fragments: list[dict[str, Any]]


class _GanttReportItemRequired(TypedDict):
    id: str
    title: str
    metrics: list[dict[str, Any]]


class GanttReportItem(_GanttReportItemRequired, total=False):
    cells: list[ReportCell]
    results: list[dict[str, Any]]
    readiness: str | None
    hasEstimates: bool
    readinessBasis: str | None
    awaitingAcceptance: bool
    outcome: dict[str, Any]
    workReadiness: str | None
    workEstimated: bool
    planned: bool
    composition: DeliveryComposition
    summary: GoalFragment
    escalation: GoalFragment
    status: str


class _GanttReportDataRequired(TypedDict):
    id: str
    title: str
    asOf: str
    months: list[str]
    objectives: list[dict[str, Any]]
    transfers: list[dict[str, Any]]
    readinessAsOf: str


class GanttReportData(_GanttReportDataRequired, total=False):
    formatVersion: int
    metricMonth: str
    decisions: list[dict[str, Any]]
    hasLegacyEdits: bool
    readOnly: bool
    snapshotId: str | None
    planRevision: str
    revision: str
    snapshots: list[ReportSnapshotMeta]
    period: str
    status: str
    start: str
    end: str
