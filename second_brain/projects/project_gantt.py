"""A live timeline of the work explicitly assigned to one project."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..core import storage
from ..planning.api import Planning, enrich_gantt_task_row
from .card_api import PROJECT_STATE_KEYS, CardReader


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
            project_fields = {key: project[key] for key in ("direction", *PROJECT_STATE_KEYS)}
            sources_by_field = project["fieldSources"]
            if not isinstance(sources_by_field, dict):
                raise ValueError("Проверьте поля карточки проекта.")
            project_fields["stateSources"] = {key: sources_by_field[key] for key in PROJECT_STATE_KEYS if key in sources_by_field}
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
                view["items"].append(enrich_gantt_task_row(
                    self.root, self.planning, path, record,
                    project_directions=directions, task_cards=cards, sources_cache=sources,
                ))
            self.planning.group_titles(view)
            return view
