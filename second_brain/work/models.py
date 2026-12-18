"""File views read under a vault lock, including optional unpersisted grouping cards."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Collection, Mapping, Optional, Protocol, Union

from ..core.types import EvidenceRef, Record, TaskRecord

FileChange = Union[tuple[Path, Optional[bytes], bytes], tuple[Path, Optional[bytes], bytes, Path]]
TaskEntry = tuple[Path, bytes, TaskRecord, bytes]
CardEntry = tuple[Path, bytes, Record, bytes]
GroupEntry = tuple[Path, Optional[bytes], Record, bytes]


class PlanReader(Protocol):
    root: Path

    def find(self, kind: str, identifier: str) -> CardEntry: ...
    def plan_view(self, path: Path, plan: Mapping[str, Any]) -> dict[str, Any]: ...
    def initiative_ids(self, plan_id: str) -> set[str] | None: ...


class Readiness(Protocol):
    """Only these operations need an OKR implementation at assembly time."""

    def plan_task_ids(self, root: Path, plan_ids: Collection[str]) -> dict[str, list[str]]: ...

    def visible_snapshot(self, root: Path, value: Any) -> Any: ...

    def resolve_observation_source(
        self, root: Path, source: Mapping[str, Any], *, records: dict[Path, Any],
    ) -> EvidenceRef: ...

    def current_readiness(
        self, root: Path, record: Mapping[str, Any], *, sources: dict[Path, Any] | None = None,
    ) -> dict[str, Any] | None: ...

    def current_resolution(
        self, root: Path, record: Mapping[str, Any], *, kind: str = "task", sources: dict[Path, Any] | None = None,
    ) -> dict[str, Any] | None: ...
