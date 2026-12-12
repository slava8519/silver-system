"""Coordinates, evidence and publication metadata for immutable history parts."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Optional, TypedDict

from ..core.types import EvidenceRef


class HistoryEvent(TypedDict, total=False):
    entryId: str
    date: str
    updated: str
    sources: list[EvidenceRef]
    text: str
    compact: bool


@dataclass
class Entry:
    section: str
    start: int  # inclusive, zero-based, measured from the first file line
    stop: int   # exclusive
    day: date
    native: HistoryEvent | None = None
    linked_block: bool = False
    footer_line: int | None = None  # One-based, confirmed to belong to the project.


@dataclass
class ReadCache:
    anchors: dict[Path, Counter[str]] = field(default_factory=dict)
    sources: dict[Path, object] = field(default_factory=dict)


EntryState = dict[str, dict[str, object]]
FrozenEntry = tuple[str, dict[str, object]]
Rendered = tuple[Entry, list[str], Optional[FrozenEntry]]


class ArchivedRange(TypedDict):
    section: str
    start: int
    end: int
    archiveStart: int
    sha256: str


class RetainedRange(TypedDict, total=False):
    start: int
    end: int
    currentStart: int
    sha256: str


class Lineage(TypedDict, total=False):
    retained: list[RetainedRange]
    beforeContent: str
    afterContent: str


class Origin(Lineage, total=False):
    id: str
    path: str
    revision: str
    ranges: list[ArchivedRange]
    originalLines: dict[str, str]
    entries: EntryState


class ArchivePart(TypedDict, total=False):
    path: str
    quarter: str
    entries: int
    period: str


class ArchiveResult(TypedDict, total=False):
    id: str
    type: str
    path: str
    asOf: str
    applied: bool
    archives: list[ArchivePart]
    moved: int
    skippedLinks: int
    revision: str


ArchiveWrite = tuple[Path, bytes, Origin, Path, bytes]
