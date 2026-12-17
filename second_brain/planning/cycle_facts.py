"""Freeze verified event identities without copying their text into closed plans."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator

from ..core import linked_facts, project_layout, state_store, storage
from ..project_records.api import archived_events, resolve_event_source
from .gantt_core import read_entries
from .planning import Planning


def _cards(planning: Planning, rows: list[dict[str, Any]]) -> Iterator[tuple[str, str, list[dict[str, Any]]]]:
    root = planning.root
    work = {row["id"] for row in rows if not row.get("missing")
            and state_store.get_domain(root, "task", row["id"], "linkedFacts")[0]}
    if work:
        for _, _, task, _ in planning.entries("task", work):
            entries = read_entries(task["body"].splitlines(keepends=True), "latest",
                                   base=task["body_start"], record=task, root=root)
            yield "task", task["id"], [entry for entry, _, _ in entries]
    directions = {row["direction"] for row in rows if row.get("direction")}
    if not directions:
        return
    for card in storage.record_headers(root, ("direction", "project"), skip_invalid=True):
        kind, identifier = card["type"], card["id"]
        if (identifier if kind == "direction" else card.get("direction")) not in directions:
            continue
        if not state_store.get_domain(root, kind, identifier, "linkedFacts")[0]:
            continue
        path = storage.inside_vault(root, card["path"])
        record = storage.read_record(path)
        if record["id"] != identifier:
            raise storage.ConflictError("Карточка изменилась. Повторите предпросмотр закрытия.")
        _, stream, _ = project_layout.parse_layout(record, root=root)
        events = [entry for entry, _, _ in stream if entry["field"] == "event"]
        events.extend(archived_events(root, path, record))
        yield kind, identifier, events


def freeze_event_links(planning: Planning, rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Only live, verified projections can establish a binding at this cutoff."""
    frozen: dict[str, dict[str, Any]] = {}
    records: dict[Path, Any] = {}
    with state_store.read_snapshot():
        for kind, card_id, events in _cards(planning, rows):
            for event in events:
                if not event.get("date"):
                    continue
                fact = linked_facts.fact_id(planning.root, kind, card_id, event)
                if not fact:
                    continue
                try:
                    for ref in event["sources"]:
                        resolve_event_source(planning.root, ref, records=records, bind_section=kind != "task")
                except (ValueError, OSError):
                    continue
                entry = event.get("entryId") or event["id"]
                frozen.setdefault(card_id, {})[entry] = linked_facts.closed_binding(event, fact)
    return frozen
