"""Paged, one-hop views of relationships explicitly recorded in Markdown."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence, TypedDict

from ..core import brief, storage
from ..core.api import NOTE_MARKERS, note_role, parse_note
from ..core.text_utils import normalize
from ..core.types import Record
from ..planning import api as planning
from ..planning.api import SNAPSHOT_META, SNAPSHOT_ROW, closed_metadata, frozen_rows
from ..project_records.api import read_members as project_members


GROUPS = {
    "direction": ("directions", "Направления"),
    "project": ("projects", "Проекты"),
    "note": ("notes", "Заметки"),
    "task": ("tasks", "Задачи и вехи"),
    "plan": ("plans", "Планы"),
}
SPECIAL = {"unassigned": "Без направления", "broken": "Направление не найдено"}
LABELS = {
    "direction": {"project": "Проекты направления", "note": "Заметки направления", "task": "Работы направления"},
    "project": {"direction": "Направление проекта", "task": "Работы проекта", "plan": "Включён в планы",
                "note": "Окружения"},
    "note": {"direction": "Направление заметки", "project": "Связанные проекты"},
    "task": {"direction": "В направлении", "project": "В проекте", "plan": "Входит в планы"},
    "plan": {"project": "Проекты плана", "task": "Работы плана"},
}


class Source(TypedDict):
    id: str
    path: str
    line: int
    revision: str


class Snapshot(TypedDict, total=False):
    title: str | None
    kind: str | None
    missing: bool


# The map augments a card with different presentation fields for each relationship.
Card = dict[str, Any]


@dataclass
class Edge:
    target: str
    kind: str
    relation: str
    source: Source
    snapshot: Snapshot | None = None
    unresolved: bool = False


def _plan_links(
    record: Record, closed: dict[str, Any] | None, *, root: Path | None = None
) -> Iterator[tuple[str, str, int, Snapshot | None]]:
    """Yield each direct target with its evidence line and optional frozen values."""
    body = record["body"]
    lines = body.splitlines()
    start = record["body_start"]
    if closed is not None:
        rows = frozen_rows(record, closed)
        for row in rows:
            yield row["id"], "task", row["snapshotLine"], {
                "title": row.get("title"), "kind": row.get("kind"), "missing": row.get("missing", False)}
        projects = closed.get("includedProjects", [])
        if projects:
            if "### Проекты, включённые в план на момент закрытия" in lines:
                first = start + lines.index("### Проекты, включённые в план на момент закрытия") + 2
            else:
                first = start
            for index, project in enumerate(projects, first):
                yield project["id"], "project", index, {"title": project.get("title")}
        return
    direct, line_by_id, _, _ = planning.membership_lines(body, root=root, record=record)
    for identifier in direct:
        idx = line_by_id.get(identifier, 0)
        yield identifier, "task", start + idx, None
    projects, _ = project_members(lines, root=root, plan=record)
    for identifier, (index, _) in projects.items():
        yield identifier, "project", start + max(index, 0), None


class _Catalog:
    """In-memory reading of one vault generation. Bodies stay out of the response."""

    def __init__(self, service: planning.Planning, focus_id: str | None = None, *, read_source: bool = False) -> None:
        self.root: Path = service.root
        self.cards: dict[str, Card] = {}
        self.aliases: dict[str, list[str]] = {}
        self.edges: defaultdict[tuple[str, str], defaultdict[str, list[Edge]]] = defaultdict(lambda: defaultdict(list))
        self.unassigned: list[str] = []
        self.issues: dict[str, dict[str, str]] = {}
        self.direction_links: dict[str, str] = {}
        self.source_text: str | None = None
        self.unreadable_focus: list[str] = []

        def unreadable(path: Path, error: Exception) -> None:
            relative = path.relative_to(self.root).as_posix()
            key = relative
            if focus_id:
                try:
                    if storage.header_has(storage.read_header(path), b"id:", focus_id):
                        key = focus_id
                        self.unreadable_focus.append(relative)
                except (OSError, ValueError):
                    pass
            self.issues[key] = {"path": relative, "message": str(error)[:brief.EXCERPT_LENGTH]}

        def entries() -> Iterator[tuple[Path, Record]]:
            for path, record in storage.iter_records(self.root, on_error=unreadable):
                if read_source and record["id"] == focus_id:
                    raw = storage.read_record(path, include_raw=True)
                    if raw["revision"] != record["revision"]:
                        raise storage.ConflictError("Карточка изменилась. Обновите карту.")
                    self.source_text = raw["raw"]
                yield path, record
            for kind in planning.FOLDERS:
                for path, data, record, _ in service.read_entries(kind, on_error=unreadable, include_duplicates=True):
                    if read_source and record["id"] == focus_id:
                        self.source_text = data.decode("utf-8")
                    yield path, record

        with storage.vault_lock(self.root, write=False):
            unique, self.conflicts = storage.partition_records(entries(), lambda record: record["id"])
            for key, paths in self.conflicts.items():
                relative = [p.relative_to(self.root).as_posix() for p in paths]
                self.issues[key] = {"path": relative[0], "message": storage.duplicate_message(relative)}
            rows = tuple(unique)
            self.note_roles = {r["id"]: role for _, r in rows if (role := note_role(r))}
            for path, record in rows:
                self._add(path, record)
        self.broken = [key for key, target in self.direction_links.items()
                       if self.cards.get(target, {}).get("type") != "direction"]

    def _add(self, path: Path, record: Record) -> None:
        key, kind = record["id"], record["type"]
        relative = path.relative_to(self.root).as_posix()
        source: Source = {"id": key, "path": relative, "line": record["field_lines"]["title"], "revision": record["revision"]}
        card: Card = {"id": key, "type": kind, "title": record["title"], "path": relative, "source": source}
        self.cards[key] = card
        role = self.note_roles.get(key)
        if role:
            card["noteRole"] = role
            for target, row in parse_note(role, record["body"]).references.items():
                ref: Source = {**source, "line": record["body_start"] + row}
                if role == "environment":
                    self._edge(card, target, "project", ref, "Проект", "Окружение")
                else:
                    self._edge(card, target, "note", ref, "Окружение", "Разбор",
                               unresolved=self.note_roles.get(target) != "environment")
        aliases = [a for a in record["aliases"] if not role or a not in NOTE_MARKERS]
        self.aliases[key] = aliases
        if aliases:
            card["aliases"] = [alias[:brief.EXCERPT_LENGTH] for alias in aliases[:2]]
        if kind == "task":
            card["kind"] = "milestone" if record.get("task_kind") == "milestone" else "task"
        if kind == "plan":
            self._plan(card, record, source)
        if kind in ("note", "project", "task"):
            direction = record.get("direction")
            if direction:
                self.direction_links[key] = direction
                self._edge(card, direction, "direction", {**source, "line": record["field_lines"]["direction"]},
                           "Относится к направлению", "В этом направлении")
            elif not record.get("project"):
                self.unassigned.append(key)
            project = record.get("project")
            if kind == "task" and isinstance(project, str) and project:
                self._edge(card, project, "project", {**source, "line": record["field_lines"]["project"]},
                           "Работа проекта", "Работа проекта")

    def _plan(self, card: Card, record: Record, source: Source) -> None:
        try:
            closed = closed_metadata(record)
            # Validate the whole membership before publishing any reverse or forward edge.
            links = list(_plan_links(record, closed, root=self.root))
        except ValueError as error:
            card["status"] = "unavailable"
            self.issues[card["id"]] = {"path": card["path"], "message": str(error)[:brief.EXCERPT_LENGTH]}
            return
        card["status"] = "closed" if closed else "active"
        if closed:
            card["title"] = closed["title"]
            if record["title"] != closed["title"]:
                lines = record["body"].splitlines()
                meta_line = next((i for i, value in enumerate(lines) if value.startswith(SNAPSHOT_META)), len(lines))
                visible = "План — " + storage.markdown_label(closed["title"])
                fallback = meta_line if meta_line < len(lines) else 0
                index = next((i for i in range(meta_line - 1, -1, -1) if lines[i] == visible), fallback)
                card["source"] = {**source, "line": record["body_start"] + index}
        for target, kind, line, snapshot in links:
            if snapshot is not None:
                label = "В снимке плана"
            elif kind == "project":
                label = "Проект включён в план"
            else:
                label = "Работа включена в план"
            self._edge(card, target, kind, {**source, "line": line}, label, label, snapshot)

    def warnings(self, focus_id: str | None) -> dict[str, object]:
        if not self.issues:
            return {}
        keys = list(self.issues)
        if focus_id is not None and focus_id in self.issues:
            keys.remove(focus_id)
            keys.insert(0, focus_id)
        return {"warnings": [self.issues[key] for key in keys[:3]], "warningTotal": len(keys)}

    def _edge(
        self, card: Card, target: str, kind: str, source: Source,
        forward: str, reverse: str, snapshot: Snapshot | None = None, *, unresolved: bool = False,
    ) -> None:
        # Include the expected source type. A stale ID pointing at another kind is still a broken link.
        self.edges[card["id"], card["type"]][kind].append(Edge(target, kind, forward, source, snapshot, unresolved))
        if not unresolved:
            self.edges[target, kind][card["type"]].append(Edge(card["id"], card["type"], reverse, source))

    def grouped_edges(self, card: Card) -> Mapping[str, Sequence[Edge]]:
        return self.edges.get((card["id"], card["type"]), {})

    def neighbors(self, card: Card) -> Iterator[Edge]:
        for edges in self.grouped_edges(card).values():
            yield from edges

    def label(self, card: Card, kind: str, edges: Sequence[Edge]) -> str:
        if kind == "note" and card.get("noteRole"):
            return "Разборы" if card["noteRole"] == "environment" else "Окружение"
        if card.get("status") == "closed":
            return {"task": "Работы на момент закрытия", "project": "Проекты на момент закрытия"}.get(kind, GROUPS[kind][1])
        if kind == "plan" and edges:
            statuses = {self.cards[edge.target]["status"] for edge in edges}
            if statuses == {"closed"}:
                return "В снимках закрытых планов"
            if "closed" in statuses:
                return "Действующие и закрытые планы"
        return LABELS[card["type"]].get(kind, GROUPS[kind][1])

    def focus(self, key: str | None) -> Card:
        if not key:
            raise ValueError("Укажите ID карточки для карты.")
        if key in self.conflicts:
            raise storage.ConflictError(self.issues[key]["message"])
        if self.unreadable_focus and (key in self.cards or len(self.unreadable_focus) > 1):
            paths = self.unreadable_focus + ([self.cards[key]["path"]] if key in self.cards else [])
            raise storage.ConflictError("Один ID найден в нескольких файлах: " + ", ".join(paths))
        if key not in self.cards:
            if key in self.issues:
                issue = self.issues[key]
                raise ValueError(f"{issue['path']} — {issue['message']}")
            raise FileNotFoundError(f"Карточка не найдена: {key}")
        card = self.cards[key].copy()
        if card["type"] == "task":
            for edge in self.neighbors(card):
                target = self.cards.get(edge.target, {})
                if target.get("type") == "project" and edge.kind == "project":
                    card["projectId"] = edge.target
                elif edge.kind == "plan" and target.get("status") == "active":
                    card.setdefault("planId", edge.target)
        brief.clip_fields(card, ("title",))
        return card

    def related(self, edge: Edge) -> Card:
        target = self.cards.get(edge.target)
        if edge.unresolved or not target or target["type"] != edge.kind:
            target = {"id": edge.target, "type": edge.kind, "path": None, "title": edge.target, "missing": True}
        item = {**target, "relation": edge.relation, "source": edge.source}
        if edge.snapshot is not None:
            item["title"] = edge.snapshot.get("title") or edge.target
            if edge.kind == "task":
                item["kind"] = edge.snapshot.get("kind")
            if edge.snapshot.get("missing") or not edge.snapshot.get("title"):
                item["missingAtClose"] = True
            item.pop("aliases", None)
        return item

    def special_items(self, group: str) -> Iterator[Card]:
        if group == "unassigned":
            return (self.cards[key] for key in self.unassigned)
        return ({**self.cards[key], "relation": "Направление не найдено",
                 "source": next(edge.source for edge in self.neighbors(self.cards[key]) if edge.kind == "direction")}
                for key in self.broken)

    def page(self, items: Iterable[Card], search: str, offset: int, limit: int) -> dict[str, Any]:
        term = normalize(search.strip())
        def aliases_for(card: Card) -> Sequence[str]:
            # Only current, resolved cards expose aliases. Snapshots carry their own titles.
            return self.aliases[card["id"]] if card.get("aliases") else ()

        def order(card: Card) -> tuple[int, str, str, str] | None:
            title = normalize(card["title"])
            if not term or term == title:
                rank = 0
            else:
                aliases = [normalize(name) for name in aliases_for(card)]
                if term in aliases:
                    rank = 1
                elif any(value.startswith(term) for value in [title, *aliases]):
                    rank = 2
                elif any(term in value for value in [title, *aliases]):
                    rank = 3
                else:
                    return None
            return rank, title, card["type"], card["id"]

        scored = [(sort_key, card) for card in items if (sort_key := order(card)) is not None]
        scored.sort(key=lambda entry: entry[0])
        results = [dict(card) for _, card in scored[offset:offset + limit]]
        for item in results:
            if term and term != normalize(item["title"]):
                aliases = aliases_for(item)
                alias = next((name for name in aliases if term == normalize(name)), None)
                if alias is None and term not in normalize(item["title"]):
                    alias = next((name for name in aliases if term in normalize(name)), None)
                if alias:
                    item["matchedAlias"] = alias
                    brief.clip_fields(item, ("matchedAlias",))
            brief.clip_fields(item, ("title",))
        return {"name": self.root.name, "items": results, "total": len(scored), "offset": offset, "limit": limit}


class RelationMap:
    def __init__(self, root: Path | str) -> None:
        self.planning = planning.Planning(root)

    def query(
        self, action: str = "home", id: str | None = None, group: str | None = None,
        query: str = "", offset: int = 0, limit: int = 5,
    ) -> dict[str, Any]:
        if action not in ("home", "focus", "group", "search"):
            raise ValueError("Выберите обзор, поиск, карточку или группу связей.")
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Укажите неотрицательное смещение и от 1 до 100 результатов.")
        if not isinstance(query, str):
            raise ValueError("Строка поиска должна быть текстом.")
        catalog = _Catalog(self.planning, id)
        warnings = catalog.warnings(id)
        if action == "search":
            return {**catalog.page(catalog.cards.values(), query, offset, limit), **warnings}
        if action == "home":
            result = catalog.page((card for card in catalog.cards.values() if card["type"] == "direction"),
                                  query, offset, limit)
            for card in result["items"]:
                counts = dict.fromkeys(("project", "note", "task"), 0)
                for kind, edges in catalog.grouped_edges(card).items():
                    counts[kind] = len(edges)
                card["counts"] = counts
            return {**result, "unassigned": len(catalog.unassigned), "broken": len(catalog.broken), **warnings}
        if action == "group" and group is not None and group in SPECIAL and not id:
            return {**catalog.page(catalog.special_items(group), query, offset, limit), "label": SPECIAL[group],
                    "focus": None, **warnings}
        focus = catalog.focus(id)
        groups = catalog.grouped_edges(focus)
        if action == "group":
            for kind, (key, _) in GROUPS.items():
                if group == key:
                    edges = groups.get(kind, ())
                    rows = (catalog.related(edge) for edge in edges)
                    return {**catalog.page(rows, query, offset, limit), "label": catalog.label(focus, kind, edges),
                            "focus": focus, **warnings}
            raise ValueError("Выберите существующую группу связей.")
        preview = []
        for kind, (key, _) in GROUPS.items():
            edges = groups.get(kind, ())
            if not edges:
                continue
            items = []
            if len(edges) <= 3:
                items = catalog.page((catalog.related(edge) for edge in edges), "", 0, 3)["items"]
            preview.append({"key": key, "label": catalog.label(focus, kind, edges), "total": len(edges), "items": items})
        return {"name": catalog.root.name, "focus": focus, "groups": preview, **warnings}

    def read_source(self, id: str | None, line: int, revision: str | None = None) -> dict[str, Any]:
        if type(line) is not int or line < 1:
            raise ValueError("Укажите положительный номер строки.")
        catalog = _Catalog(self.planning, id, read_source=True)
        card = catalog.focus(id)
        sources = [edge.source for edge in catalog.neighbors(card) if edge.source["id"] == id]
        if card.get("source"):
            sources.append(card["source"])
        if revision is not None and (not sources or sources[0]["revision"] != revision):
            raise storage.ConflictError("Источник изменился. Обновите карту и откройте строку заново.")
        if not any(source["line"] == line for source in sources):
            raise ValueError("Строка не является источником карточки или её прямой связи.")
        if catalog.source_text is None:
            raise storage.ConflictError("Источник изменился. Обновите карту и откройте строку заново.")
        text = catalog.source_text.splitlines()[line - 1].partition(SNAPSHOT_ROW)[0]
        result = {"id": id, "path": card["path"], "line": line, "text": text}
        brief.clip_fields(result, ("text",))
        return result
