"""Resolve the current links of one selected environment, analysis or work card."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator

from ..core import storage
from ..core.api import NOTE_MARKERS, apply_revision, note_role, page, parse_note
from ..core.types import Record


def _headers(root: Path, catalog: storage.HeaderCatalog) -> Iterator[tuple[Path, Record]]:
    for path, header in catalog.rows(root):
        try:
            record, _ = storage.parse_record(path, header)
        except ValueError:
            continue
        yield path, record


def _related(
    root: Path, cards: dict[str, tuple[Path, Record]], kind: str, identifier: str,
) -> list[dict[str, Any]]:
    related = []
    for path, header in cards.values():
        if note_role(header) != kind:
            continue
        try:
            record = storage.read_record(path)
        except (OSError, ValueError):
            continue
        if (record["id"] == header["id"] and identifier in record["body"]
                and note_role(record) == kind and identifier in parse_note(kind, record["body"]).references):
            related.append(_summary(root, path, record))
    return related


def _summary(root: Path, path: Path, record: Record) -> dict[str, Any]:
    return {"id": record["id"], "type": record["type"], "title": record["title"],
            "direction": record["direction"], "path": path.relative_to(root).as_posix()}


def source_contexts(root: Path, identifier: str, source_key: str, *, limit: int, offset: int) -> dict[str, Any]:
    """Read only one environment. No index, reverse links or external MCP calls."""
    path = storage.find_record(root, identifier)
    record = storage.read_record(path)
    if record["id"] != identifier or note_role(record) != "environment":
        raise ValueError("Для source_key укажите точный ID заметки environment/v1.")
    sources = parse_note("environment", record["body"], body_start=record["body_start"]).sources
    if source_key not in sources.keys:
        raise ValueError("Укажите объявленный ключ MCP из единственного раздела источников окружения.")
    apply_revision(root, record)
    selection = page((row for row in sources.contexts if row["source"] == source_key), limit, offset)
    return {
        "id": identifier, "sourceKey": source_key, "path": path.relative_to(root).as_posix(),
        "revision": record["revision"], "warnings": sources.warnings[:5], "warningTotal": len(sources.warnings),
        "items": selection["items"], "total": len(selection["items"]), "totalMatching": selection["total"],
        "offset": offset, "truncated": selection["truncated"],
    }


def add_environment_context(root: Path, card: dict[str, Any], catalog: storage.HeaderCatalog) -> None:
    """Use one header snapshot. Only reverse links require other marked notes' bodies."""
    kind = note_role(card)
    if not kind and card["type"] not in ("direction", "project"):
        if card["type"] == "note" and set(NOTE_MARKERS).issubset(card["aliases"]):
            card["warnings"] = ["Оставьте один маркер заметки — environment/v1 или analysis/v1."]
        return
    unique, conflicts = storage.partition_records(_headers(root, catalog), lambda row: row["id"])
    cards = {row["id"]: (path, row) for path, row in unique}
    identifier = card["id"]
    if identifier in conflicts:
        # A file opened by path remains readable, but other notes cannot identify it uniquely.
        card["warnings"] = [storage.duplicate_message([path.relative_to(root) for path in conflicts[identifier]])]
        return
    if card["type"] == "direction":
        card["environments"] = [_summary(root, path, row) for path, row in cards.values()
                                if row["direction"] == identifier and note_role(row) == "environment"]
    elif card["type"] == "project":
        card["environments"] = _related(root, cards, "environment", identifier)
    elif kind:
        note = parse_note(kind, card["body"], body_start=card["body_start"])
        view: dict[str, Any] = {"sections": note.sections, "warnings": note.warnings}
        if kind == "analysis":
            target = next(iter(note.references), None)
            view.update(environmentId=target, environment=None)
            if target:
                if target in cards and note_role(cards[target][1]) == "environment":
                    view["environment"] = _summary(root, *cards[target])
                else:
                    note.warnings.append(f"Не найдено однозначное окружение с ID {target}.")
        else:
            view.update(sourceKeys=note.sources.keys, sourceContexts=note.sources.contexts)
            projects = []
            for target in note.references:
                if target in cards and cards[target][1]["type"] == "project":
                    projects.append(_summary(root, *cards[target]))
                else:
                    note.warnings.append(f"Не найден однозначный проект с ID {target}.")
            view.update(projectIds=list(note.references), projects=projects, analyses=_related(root, cards, "analysis", identifier))
        card[kind] = view
