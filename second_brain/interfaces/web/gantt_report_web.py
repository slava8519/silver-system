"""HTTP endpoints for Gantt delivery reports and sealed editions."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from .http_params import validate_keys
from ...planning.api import GanttReport


def report_request(root: Path, path: str, data: Mapping[str, Any], post: bool) -> dict[str, Any] | None:
    identifier = data.get("id")
    if not isinstance(identifier, str) or not identifier:
        raise ValueError("Укажите план.")
    legacy = data.get("legacy", "0")
    if legacy not in ("0", "1", 0, 1):
        raise ValueError("Укажите формат отчёта.")
    service = GanttReport(root, legacy=legacy in ("1", 1), metric_month=data.get("metricMonth"))
    common = {"id", "asOf", "legacy", "metricMonth"}
    if not post and path == "/api/plan/report":
        validate_keys(data, allowed=common | {"snapshotId"}, message="Укажите план, дату отчёта или снимок.")
        if "snapshotId" in data and "metricMonth" in data:
            raise ValueError("Укажите план, дату отчёта или снимок.")
        return service.view(identifier, data.get("asOf"), snapshot_id=data.get("snapshotId"))
    if post and path in ("/api/plan/report/edit", "/api/plan/report/save"):
        edit = path.endswith("/edit")
        payload = "fragments" if "fragments" in data else "cells"
        required = {"id", "asOf", "revision"} | ({payload} if edit else set())
        validate_keys(
            data,
            required=required,
            optional=common,
            message="Укажите план, дату, ревизию и только изменяемые поля.",
        )
        day, revision = data["asOf"], data["revision"]
        if edit:
            write = service.brief if payload == "fragments" else service.edit
            return write(identifier, day, revision, data[payload], actor="manual")
        return service.save(identifier, day, revision)
    return None
