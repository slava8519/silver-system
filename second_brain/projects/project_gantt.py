"""A live timeline of the work explicitly assigned to one project."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from ..core import storage
from ..okr.api import current_readiness
from ..planning.api import Planning, predecessor_section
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
                           predecessors=self._predecessors(row, record, cards))
                view["items"].append(row)
            self.planning.group_titles(view)
            return view

    def _predecessors(
        self, row: Mapping[str, Any], record: Mapping[str, Any],
        cards: Mapping[str, tuple[Path, Mapping[str, Any]]],
    ) -> list[dict[str, Any]]:
        _, links, _ = predecessor_section(record, root=self.root)
        predecessors = []
        for key, index in links.items():
            edge = {"id": key, "linkPath": row["path"], "linkLine": record["body_start"] + index}
            if key in cards:
                path, predecessor = cards[key]
                edge.update(title=predecessor["title"], path=path.relative_to(self.root).as_posix(),
                            kind="milestone" if predecessor.get("task_kind") == "milestone" else "task",
                            external=predecessor.get("project") != row["project"])
            else:
                edge.update(title=key, path=None, kind=None, external=True, missing=True)
            predecessors.append(edge)
        return predecessors
