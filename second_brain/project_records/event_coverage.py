"""Bounded diagnostics for events omitted by a calendar filter."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence


@dataclass
class EventCoverage:
    limit: int
    offset: int
    include_archived: bool = True
    date_basis: str = "event"
    undated: int = 0
    dated: int = 0
    items: list[dict[str, Any]] = field(default_factory=list)

    def collect(
        self, events: Sequence[Mapping[str, Any]], record_id: str, relative: str,
        start: str | None, end: str | None,
    ) -> None:
        for event in events:
            if event.get("splitParts"):
                continue
            day = event.get("reportedOn" if self.date_basis == "reported" else "date")
            if day:
                if (not start or start <= day) and (not end or day <= end):
                    self.dated += 1
                continue
            if self.undated >= self.offset and len(self.items) < min(self.limit, 5):
                row = {"recordId": record_id, "path": event.get("path", relative), "line": event["line"]}
                for key in ("entryId", "archiveId", "reportedOn", "splitFrom"):
                    if event.get(key):
                        row[key] = event[key]
                self.items.append(row)
            self.undated += 1

    def result(self, unreadable: int, **extra: Any) -> dict[str, Any]:
        coverage = {
            "dateBasis": self.date_basis,
            "datedMatches": self.dated,
            "undatedEvents": self.undated if not unreadable else None,
            "undatedScope": "liveAndSelectedArchives" if self.include_archived else "live",
            "undatedComplete": not unreadable,
            "unreadableEventStreams": unreadable,
            **extra,
        }
        if not self.undated:
            return {"coverage": coverage}
        end = self.offset + len(self.items)
        return {
            "coverage": coverage,
            "undated": {"total": self.undated, "items": self.items, "offset": self.offset,
                        "truncated": end < self.undated,
                        **({"nextOffset": end} if end < self.undated else {})},
        }
