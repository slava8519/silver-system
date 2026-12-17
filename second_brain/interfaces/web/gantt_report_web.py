"""HTTP endpoints for the monthly plan report."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from ...planning.api import GanttReport


def report_request(root: Path, path: str, data: Mapping[str, Any], post: bool) -> dict[str, Any] | None:
    identifier = data.get("id")
    if not isinstance(identifier, str) or not identifier:
        raise ValueError("Укажите план для отчёта.")
    service = GanttReport(root)
    if not post and path == "/api/plan/report":
        if data.keys() - {"id", "asOf", "snapshotId"}:
            raise ValueError("Укажите план, дату отчёта или снимок.")
        return service.view(identifier, data.get("asOf"), snapshot_id=data.get("snapshotId"))
    if post and path in ("/api/plan/report/edit", "/api/plan/report/save"):
        edit = path.endswith("/edit")
        if set(data) != {"id", "asOf", "revision"} | ({"cells"} if edit else set()):
            raise ValueError("Для записи отчёта укажите план, дату, ревизию и только изменяемые поля.")
        day, revision = data["asOf"], data["revision"]
        if edit:
            return service.edit(identifier, day, revision, data["cells"], actor="manual")
        return service.save(identifier, day, revision)
    return None
