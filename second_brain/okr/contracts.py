"""Structural contracts shared by OKR readers and mutation helpers."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any, Optional, Protocol, TypedDict

from ..core.types import Record


PROPOSAL_FIELDS: frozenset[str] = frozenset({
    "proposedMonth", "proposalActor", "proposalReason", "proposalSources",
})
CANONICAL_KR_KINDS: tuple[str, ...] = ("deadline", "monthly_metric", "quarterly_metric")
KR_OUTCOME_MODES: tuple[str, ...] = (*CANONICAL_KR_KINDS, "metric")
CRITERION_PERIODS: tuple[str, ...] = ("point", "month", "quarter", "test", "check")
CRITERION_HISTORY_KEYS: tuple[str, ...] = ("history", "baselineHistory", "resolutionHistory", "targetHistory")
OPERATOR_SYMBOLS: dict[str, str] = {"<=": "≤", ">=": "≥", "=": "="}
RESOLUTION_STATUSES: tuple[str, ...] = ("measured", "accepted_by_stakeholder", "cancelled")


def format_plain_decimal(value: Decimal) -> str:
    """Format a Decimal in plain fixed-point notation without trailing zeros."""
    if value == 0:
        return "0"
    text = format(value, "f")
    return (text.rstrip("0").rstrip(".") if "." in text else text) or "0"


CardEntry = tuple[Path, bytes, Record, bytes]
StateUpdate = tuple[Path, Optional[bytes], bytes]
WeightRows = dict[tuple[str, str], tuple[Optional[int], str]]


class ObjectiveFields(TypedDict):
    id: str
    title: str
    planId: str
    direction: str
    revision: str
    path: str


class Objective(ObjectiveFields, total=False):
    creation_hash: str | None
    directionTitle: str | None
    results: list[dict[str, Any]]


class ProgressPacket(TypedDict, total=False):
    formula: str
    count: int
    value: str | None
    weightSum: str | None
    missingWeights: list[str]
    missingValues: list[str]
    hasEstimates: bool
    status: str
    contributions: dict[str, str | None]
    effectiveWeights: dict[str, str | None]
    retained: bool
    readinessBasis: str
    awaitingAcceptance: bool
    childValue: str | None
    childHasEstimates: bool
    childFormula: str
    closedMonths: dict[str, int]


class PlanService(Protocol):
    def find(self, kind: str, identifier: str) -> CardEntry: ...
    def task(self, task_id: str) -> dict[str, Any]: ...
    def prepare_create(
        self, kind: str, title: str, options: dict[str, Any], request_id: str,
    ) -> tuple[str, Path, bytes | None, Record]: ...


class ResultService(Protocol):
    root: Path

    @property
    def planning(self) -> PlanService: ...
    def find(self, identifier: str) -> CardEntry: ...
    def objective(self, identifier: str) -> Objective: ...
    def board(self, plan_id: str) -> dict[str, Any]: ...
    def active_plan(self, identifier: str) -> tuple[Path, Record]: ...
    def summarize(
        self, path: Path, record: Record, *, detailed: bool, criteria: dict[str, dict[str, Any]] | None = None,
        ledger: list[tuple[None, dict[str, Any]]] | None = None,
    ) -> dict[str, Any]: ...
    def measure(
        self,
        identifier: str,
        *,
        value: object,
        date: str,
        source: object,
        revision: str,
        numerator: object = None,
        denominator: object = None,
        literal_span: object = None,
        display_note: str | None = None,
    ) -> dict[str, Any]: ...
