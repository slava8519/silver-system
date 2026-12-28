"""HTTP adapter for atomic unified key result creation (`POST /api/plan/okr/create`)."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ...vault.api import okr_create

_REQUIRED = frozenset({"objectiveId", "title", "requestId"})
_OPTIONAL = frozenset({
    "krKind",
    "unit",
    "target",
    "weight",
    "contextProjectId",
    "taskIds",
    "outcome",
    "criteria",
    "ownerConfirmed",
    "reason",
})


def create_kr_request(root: Path, data: Mapping[str, Any]) -> dict[str, Any]:
    """Validate HTTP payload and atomically create a KR with criteria, outcome, weight, and project."""
    req_id = data.get("requestId")
    if (
        not _REQUIRED <= data.keys()
        or data.keys() - _REQUIRED - _OPTIONAL
        or not isinstance(req_id, str)
        or not req_id.strip()
    ):
        raise ValueError("Проверьте поля формы и ключ запроса на создание.")
    title = data["title"] if isinstance(data["title"], str) else ""
    objective_id = data["objectiveId"] if isinstance(data["objectiveId"], str) else ""
    task_ids = () if data.get("taskIds") is None else data["taskIds"]
    criteria = () if data.get("criteria") is None else data["criteria"]
    reason = "" if data.get("reason") is None else data["reason"]
    return okr_create(
        root,
        title=title,
        request_id=req_id,
        objective_id=objective_id,
        kr_kind=data.get("krKind"),
        unit=data.get("unit"),
        target=data.get("target"),
        weight=data.get("weight"),
        context_project_id=data.get("contextProjectId"),
        task_ids=task_ids,
        outcome=data.get("outcome"),
        criteria=criteria,
        owner_confirmed=data.get("ownerConfirmed", False),
        reason=reason,
        actor="manual",
        interface="web",
    )
