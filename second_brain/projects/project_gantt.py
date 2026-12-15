"""A live timeline of the work explicitly assigned to one project."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..core import storage
from ..okr.api import current_readiness
from ..planning.api import Planning, project_predecessors
from .card_api import CardReader


class ProjectGantt:
    def __init__(self, root: Path | str) -> None:
        self.planning = Planning(root)
        self.root = self.planning.root

    def view(self, project_id: str) -> dict[str, Any]:
        with storage.vault_lock(self.root, write=False):
            project = CardReader(self.root).get_record(project_id, current=True)
            if project["type"] != "project":
                raise ValueError("Выберите ID проекта для Ганта.")
            fields = ("id", "title", "path", "revision")
            summary = {key: project[key] for key in fields}
            state = ("status", "projectStart", "due", "nextStep")
            project_fields = {key: project[key] for key in ("direction", *state)}
            sources_by_field = project["fieldSources"]
            if not isinstance(sources_by_field, dict):
                raise ValueError("Проверьте поля карточки проекта.")
            project_fields["stateSources"] = {key: sources_by_field[key] for key in state if key in sources_by_field}
            project_fields["projectUpdates"] = project["projectUpdates"]
            view: dict[str, Any] = {**summary, "scope": "project", "project": {**summary, **project_fields},
                    "items": [], "tree": [], "objectives": []}

            # Index task cards once for resolving predecessor IDs across project boundaries.
            # Plan memberships, frozen rows and OKR context do not assign work to a project.
            cards = {}
            selected = []
            for path, _, record, _ in self.planning.entries("task"):
                cards[record["id"]] = (path, record)
                if record.get("project") == project_id:
                    selected.append((path, record))
            direction = project["direction"]
            directions = {project_id: direction if isinstance(direction, str) else None}
            sources: dict[Path, Any] = {}
            for path, record in selected:
                row = self.planning.task_summary(path, record, directions)
                row.update(projectLine=record["field_lines"].get("project"),
                           status=record.get("status"), statusLine=record["field_lines"].get("status"),
                           readiness=current_readiness(self.root, record, sources=sources),
                           predecessors=project_predecessors(self.root, row, record, cards))
                view["items"].append(row)
            self.planning.group_titles(view)
            return view
