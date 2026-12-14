"""Resolve a scoped Inbox view from applied, source-backed review steps."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from ..core import storage
from ..core.types import Record
from . import inbox_core, receipts_api


@dataclass
class _Match:
    line: int | None = None
    unknown: bool = True
    stale: bool = False


class ArrivalScope:
    """One view under the read lock, with each source classified at most once."""

    def __init__(
        self, root: Path, direction: str | None, project_id: str | None, *, title: tuple[str, str] | None = None,
    ) -> None:
        matches: list[str] = []

        def headers() -> Iterator[tuple[Path, Record]]:
            for path in storage.iter_markdown_paths(root):
                try:
                    record, _ = storage.parse_record(path, storage.read_header(path))
                except ValueError:
                    continue
                # Match before partitioning. A conflicting ID must never hide a second exact title.
                if title and record["type"] == title[0] and record["title"].strip().casefold() == title[1]:
                    matches.append(record["id"])
                yield path, record

        unique, conflicts = storage.partition_records(headers(), lambda record: record["id"])
        if title:
            if not matches:
                raise ValueError("Карточка выбранного типа с таким названием не найдена. Проверьте название или укажите ID.")
            if len(matches) != 1 or matches[0] in conflicts:
                raise ValueError("Название или ID карточки неоднозначны. Уточните область по уникальному ID.")
            if title[0] == "direction":
                direction = matches[0]
            else:
                project_id = matches[0]
        self.root = root
        self.direction = direction
        self.project_id = project_id
        cards = [record for _, record in unique]
        self.directions = {r["id"] for r in cards if r["type"] == "direction"}
        self.projects = {r["id"]: r["direction"] for r in cards if r["type"] == "project"}
        if direction is not None and (not isinstance(direction, str) or not direction.strip() or direction not in self.directions):
            raise ValueError("Укажите ID существующего направления.")
        if project_id is not None:
            if not isinstance(project_id, str) or not project_id.strip() or project_id not in self.projects:
                raise ValueError("Укажите ID существующего проекта.")
            if direction is not None and self.projects[project_id] != direction:
                raise ValueError("Проект должен принадлежать выбранному направлению.")
        self.unknown = 0
        self.stale = 0
        # A damaged header or a lost receipt may leave only the content ID.
        self.unresolved: set[str] = set()

    def _link(self, action: dict[str, Any], step: dict[str, Any]) -> tuple[str, str | None] | None:
        direction = action.get("direction")
        if not isinstance(direction, str) or direction not in self.directions:
            return None
        if step["kind"] in inbox_core.DIRECTION_ACTIONS:
            return (direction, None) if step.get("direction") == direction else None
        # A project result stores the project ID. The action holds the direction
        # at review time. Never reinterpret a moved project under its new parent.
        project = action.get("project")
        if (not isinstance(project, str) or step.get("project") != project
                or self.projects.get(project) != direction or step.get("direction", direction) != direction):
            return None
        return direction, project

    def _review(self, digest: str, original: Path, name: Path, raw: bytes) -> _Match:
        receipt = inbox_core.receipt_path(self.root, digest)
        previous = inbox_core.receipt_bytes(receipt, digest)
        if not previous or receipts_api.receipt_header_error(
            previous.removeprefix(storage.BOM_UTF8).decode("utf-8").splitlines(), digest,
        ):
            return _Match()
        jobs, questions = inbox_core.read_journal(previous, digest, root=self.root)
        if not jobs or original.suffix not in inbox_core.EXTENSIONS:
            return _Match()
        source_path = original.relative_to(self.root).as_posix()
        if any(job["source_path"] != source_path or job["path"] != name.as_posix() for job in jobs.values()):
            return _Match()
        lines = inbox_core.decode_lines(raw)
        partial = bool(questions or inbox_core.window_remaining(jobs))
        match = _Match(unknown=partial)
        directions: set[str] = set()
        project_directions: set[str] = set()
        for job in jobs.values():
            if not job["done"] or ("window" in job and "remaining" not in job):
                match.unknown = True
            for index, step in job["steps"].items():
                if step["kind"] not in (*inbox_core.PROJECT_ACTIONS, *inbox_core.DIRECTION_ACTIONS):
                    continue  # No pending proposals, context, people, or transcript associations.
                action = job["actions"][index]
                link = self._link(action, step)
                if link is None:
                    match.unknown = match.stale = True
                    continue
                number, quote = action["line"], action["quote"]
                if not 1 <= number <= len(lines) or not quote.strip() or quote not in lines[number - 1]:
                    match.unknown = True
                    continue
                direction, project = link
                directions.add(direction)
                if project is not None:
                    project_directions.add(direction)
                if (self.direction is None or self.direction == direction) and (
                    self.project_id is None or self.project_id == project
                ):
                    match.line = match.line or number
        if not directions or (self.project_id is not None and
                              self.projects[self.project_id] in directions - project_directions):
            match.unknown = True
        return match

    def match_line(self, digest: str, original: Path | None, name: Path | None, raw: bytes) -> int | None:
        """A positive link can coexist with uncertainty about another step."""
        try:
            match = self._review(digest, original, name, raw) if original and name else _Match()
        except (ValueError, OSError, RecursionError):
            match = _Match()
        self.unknown += int(match.unknown)
        self.stale += int(match.stale)
        return match.line

    def summary(self, matched: int) -> dict[str, Any]:
        unknown = self.unknown + len(self.unresolved)
        return {
            "direction": self.direction, "projectId": self.project_id, "matched": matched,
            "unknownCount": unknown, "complete": unknown == 0, "staleCount": self.stale,
            "unknownKindCount": len(self.unresolved),
        }
