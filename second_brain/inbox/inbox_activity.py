"""Arrival dates and a compact, source-linked history of distinct Inbox materials."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Iterable, Iterator, TypedDict
from urllib.parse import urlencode

from . import arrival_view as views, inbox_core
from ..core import brief, state_store, storage
from ..core.originals import parse_cutoff, read_metadata as read_metadata, receipt_name, timestamp, PendingArrivals
from .arrival_scope import ArrivalScope
from .inbox_core import EXTENSIONS, ARCHIVE_SUFFIX, file_digest


KINDS = ("meeting", "report", "thread", "recipe", "image", "attachment", "other")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
_DATE = re.compile(r"(?<!\d)(\d{1,2}) (" + "|".join(_MONTHS) + r") (\d{4})(?!\d)", re.I)
_ISO_DATE = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
_DOT_DATE = re.compile(r"(?<!\d)(\d{2})\.(\d{2})\.(\d{4})(?!\d)")
_IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp", ".heic", ".gif", ".tif", ".tiff"})
_UNDATED = "undated"


class _Description(TypedDict):
    title: str
    kind: str


class _Material(_Description, total=False):
    sourceId: str
    scopeLine: int
    meetingDate: str
    meetingDateLine: int
    meetingDateQuote: str
    day: str | None
    dateSource: str
    dateBasis: str | None
    receivedAt: str
    path: str
    originalPath: str
    href: str
    sourceAvailable: bool
    receivedByCutoff: bool | None


def _folder_dates(files: Iterable[Path]) -> dict[Path, datetime]:
    """Finder's date added to the containing directory. mtime/birthtime can predate arrival."""
    result: dict[Path, datetime] = {}
    if sys.platform != "darwin":
        return result
    files = list(files)
    for offset in range(0, len(files), 64):
        chunk = files[offset:offset + 64]
        try:
            output = subprocess.run(
                ["/usr/bin/mdls", "-raw", "-name", "kMDItemDateAdded", *chunk],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3, check=True,
            ).stdout.split(b"\0")
        except (OSError, subprocess.SubprocessError):
            continue
        if len(output) != len(chunk):
            continue
        for path, raw in zip(chunk, output):
            try:
                result[path] = datetime.strptime(raw.decode("ascii"), "%Y-%m-%d %H:%M:%S %z").astimezone()
            except ValueError:
                pass
    return result


def record_arrival(
    root: Path, path: str, digest: str, *, received_at: datetime | None = None, basis: str = "capture",
) -> None:
    """Keep the first recorded intake date. Called under the writer's vault lock."""
    entry = prepare_arrival(root, path, digest, received_at=received_at, basis=basis)
    if entry:
        storage.replace_bytes(*entry)


def prepare_arrival(
    root: Path, path: str, digest: str, *, received_at: datetime | None = None, basis: str = "capture",
) -> tuple[Path, None, bytes] | None:
    """Prepare the first arrival for standalone publication or a keyed capture transaction."""
    if not _DIGEST.fullmatch(digest):
        raise ValueError("Некорректный SHA-256 входящего.")
    if basis == "capture" and storage.inside_vault(root, f"Sources/Processed/{digest}.md").is_file():
        return None  # A new upload cannot date an earlier review, including an unfinished one.
    folder = storage.inside_vault(root, "Sources/Arrivals")
    folder.mkdir(parents=True, exist_ok=True)
    record = storage.inside_vault(folder, digest + ".md")
    if record.exists():
        return None
    received_at = received_at or datetime.now().astimezone()
    body = ("---\ntype: inbox_arrival\nschema_version: 1\n"
            f'source_id: "{digest}"\ninbox_path: {json.dumps(path, ensure_ascii=False)}\n'
            f'received_at: "{received_at.isoformat()}"\ndate_basis: {basis}\n---\n')
    return record, None, body.encode()


def remember_inbox_date(
    root: Path, incoming: Path, digest: str, *, live_incoming: Path | None = None,
) -> None:
    """Preserve a known folder-arrival date before the queue copy is moved."""
    if storage.inside_vault(root, f"Sources/Arrivals/{digest}.md").exists():
        return
    probe = live_incoming if live_incoming is not None else incoming
    stamp = _folder_dates([probe]).get(probe)
    receipt = storage.inside_vault(root, f"Sources/Processed/{digest}.md")
    if stamp and _same_arrival(receipt, incoming.relative_to(root), stamp):
        record_arrival(root, incoming.relative_to(root).as_posix(), digest, received_at=stamp, basis="folder")


def _same_arrival(receipt: Path, name: Path, stamp: datetime) -> bool:
    # An old review followed by a new copy, possibly under another name,
    # supplies no evidence for the intake date of the originally reviewed file.
    if not receipt.exists():
        return True
    return (stamp.timestamp() <= receipt.stat().st_mtime and
            read_metadata(receipt).get("inbox_path") == name.as_posix())


def _headers(
    root: Path, relative: str, kind: str, known: set[str] | None = None,
) -> Iterator[tuple[str, Path, dict[str, str]]]:
    folder = storage.inside_vault(root, relative)
    pending = PendingArrivals(root) if relative == "Sources/Arrivals" else ()
    for path in sorted(folder.glob("*.md")):
        if path in pending:
            continue
        if known is not None and _DIGEST.fullmatch(path.stem):
            known.add(path.stem)
        if path.is_symlink() or not _DIGEST.fullmatch(path.stem) or not path.is_file():
            continue
        try:
            values = read_metadata(path)
            name = receipt_name(values, path.stem, kind)
            if name is not None:
                yield path.stem, name, values
        except (KeyError, ValueError, TypeError, FileNotFoundError):
            continue
        except OSError:
            if known is None:
                raise


@lru_cache(maxsize=2048)
def _active_digest(path: Path, fingerprint: tuple[int, ...]) -> str:
    # The metadata only keys the cache. The content hash identifies the source.
    return file_digest(path)[0]


def _digest(path: Path) -> str:
    info = path.stat()
    return _active_digest(path, (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))


def _frontmatter(lines: list[str]) -> tuple[dict[str, tuple[int, str]], int]:
    if not lines or lines[0].rstrip() != "---":
        return {}, 0
    fields: dict[str, tuple[int, str]] = {}
    has_key = False
    for number, row in enumerate(lines[1:], 2):
        if row.rstrip() in ("---", "..."):
            return (fields, number) if has_key else ({}, 0)
        if not row.strip() or row.lstrip().startswith("#") or row[0].isspace() or row.startswith("- "):
            continue
        key, sep, value = row.partition(":")
        name = key.strip()
        if not sep or not name or any(ch.isspace() for ch in name):
            return {}, 0
        has_key = True
        if name in ("kind", "meeting_date", "meetingDate"):
            try:
                fields[name] = (number, storage.parse_scalar(value))
            except ValueError:
                pass
    return {}, 0


def _parse_line_date(line: str) -> tuple[str, str] | None:
    hits = [
        (m.start(), m.end(), int(m[1]) if idx == 0 else int(m[3]),
         int(m[2]) if idx != 2 else _MONTHS.index(m[2].lower()) + 1,
         int(m[3]) if idx == 0 else int(m[1]))
        for idx, pat in enumerate((_ISO_DATE, _DOT_DATE, _DATE))
        for m in pat.finditer(line)
    ]
    for start, end, year, month, day in sorted(hits):
        try:
            return date(year, month, day).isoformat(), line[start:end]
        except ValueError:
            continue
    return None


def _content(source: Path | None, digest: str, *, verify: bool) -> bytes:
    """Verify before describing. A changed source invalidates extracted fields."""
    if source is None:
        return b""
    if source.suffix.lower() not in EXTENSIONS:
        if verify and file_digest(source)[0] != digest:
            raise ValueError("Архивное вложение изменилось.")
        return b""
    with source.open("rb") as stream:
        raw = stream.read() if verify else stream.read(4096)
    if verify and inbox_core.bytes_digest(raw) != digest:
        raise ValueError("Архивный оригинал изменился.")
    return raw


def _describe(name: Path, raw: bytes, *, scoped: bool, quote: bool) -> _Material:
    lines = raw[:4096].decode("utf-8-sig", errors="replace").splitlines()
    metadata, body_offset = _frontmatter(lines)
    explicit_kind = metadata.get("kind", (0, ""))[1].strip().lower()
    kind = (explicit_kind if explicit_kind in KINDS
            else "image" if name.suffix.lower() in _IMAGE_SUFFIXES
            else "other" if name.suffix.lower() in EXTENSIONS else "attachment")
    details: _Material = {"title": name.name, "kind": kind}
    explicit = metadata.get("meeting_date") or metadata.get("meetingDate")
    candidates: list[tuple[int, str, str]] = []
    if explicit and storage.iso_date(explicit[1]) is not None:
        candidates.append((explicit[0], explicit[1], explicit[1]))
    else:
        for number, line in enumerate(lines[body_offset:body_offset + 8], body_offset + 1):
            if parsed := _parse_line_date(line.strip(" #*\t")):
                candidates.append((number, parsed[0], parsed[1]))
                break
    if candidates:
        line_no, iso_val, excerpt = candidates[0]
        details["meetingDate"] = iso_val
        if scoped:
            details["meetingDateLine"] = line_no
        if quote:
            details["meetingDateQuote"] = excerpt
    return details


@dataclass
class _Archive:
    counts: dict[str, int]
    unknown_kind_count: int = 0


def _materials(
    root: Path, kind: str | None, scope: ArrivalScope | None, archive: _Archive | None = None,
    *, quote: bool = False,
) -> Iterator[_Material]:
    root = inbox_core.ensure_inbox_folders(root)
    detailed = archive is not None
    reviews: set[str] = set()
    if scope:
        reviews.update(p.stem for _, p in state_store.iter_state_files(root, "receipt") if _DIGEST.fullmatch(p.stem))
    names = {}
    arrivals = {}
    seen = scope.unresolved if scope else None
    for digest, name, fields in _headers(root, "Sources/Arrivals", "inbox_arrival", seen):
        received = timestamp(fields.get("received_at"))
        if received is None:
            continue
        arrivals[digest] = (received, fields.get("date_basis", "capture"))
        names[digest] = name
    reviewed = {}
    for digest, name, _ in _headers(root, "Sources/Processed", "processed_source", reviews if scope else None):
        names.setdefault(digest, name)
        reviewed[digest] = name
    originals: dict[str, Path | None] = {}
    archived_ids: set[str] = set()
    for path in storage.inside_vault(root, "Sources/Originals").iterdir():
        if not _DIGEST.fullmatch(path.stem) or not ARCHIVE_SUFFIX.fullmatch(path.suffix):
            continue
        if scope:
            reviews.add(path.stem)
        if detailed and not path.is_symlink() and path.is_file():
            archived_ids.add(path.stem)
        if path.stem in names:
            # A duplicate or unsafe original cannot provide a unique document link.
            unique = path.stem not in originals and not path.is_symlink() and path.is_file()
            originals[path.stem] = path if unique else None
    if archive is not None:
        # Count content-addressed IDs directly under Sources/Originals, independent
        # of filters. No project, kind or timing can be inferred for a lost header.
        archive.counts.update(originalIds=len(archived_ids), withoutArrival=len(archived_ids - arrivals.keys()),
                              withoutReview=len(archived_ids - reviewed.keys()),
                              withoutEitherRecord=len(archived_ids - names.keys()))
    if scope:
        scope.unresolved.update(reviews)
    active: dict[str, Path] = {}
    for path in inbox_core.list_inbox_files(root):
        try:
            digest = _digest(path)
        except FileNotFoundError:
            continue
        names.setdefault(digest, path.relative_to(root))
        if digest not in active or path.relative_to(root) == names[digest]:
            active[digest] = path
    external_dates = _folder_dates(p for d, p in active.items() if d not in arrivals and p.relative_to(root) == names[d])
    for digest, name in names.items():
        if name.parts[:2] == ("Inbox", "Transcripts") and _DIGEST.fullmatch(name.stem):
            if scope:
                scope.unresolved.discard(digest)
            continue  # The batch-generated transcript accompanies the original attachment.
        current = active.get(digest)
        original = originals.get(digest)
        source = original or current
        if scope and (source is None or (digest in reviews and not original)):
            # An active copy cannot replace a missing or ambiguous reviewed source.
            scope.unresolved.add(digest)
            continue
        try:
            # Even the day overview must verify an archived header before
            # attributing its date, kind or link to a registered source.
            # Binary attachments have no heading. For the unscoped calendar,
            # validate their links only on the page actually being returned.
            check_original = original and (detailed or original.suffix.lower() in EXTENSIONS)
            if not scope and original and check_original and _digest(original) != digest:
                raise ValueError("Архивный оригинал изменился.")
            raw = _content(source, digest, verify=scope is not None and original is not None)
            # Check its fingerprint again in case a file changed while reading.
            if not scope and source and (check_original or quote) and _digest(source) != digest:
                raise ValueError("Архивный оригинал изменился.")
        except (OSError, ValueError) as error:
            if scope:
                scope.unresolved.add(digest)
                continue
            if not detailed and not original:
                if isinstance(error, FileNotFoundError):
                    continue
                raise
            # Keep the registration, but do not attribute any content or path to it.
            source, raw = None, b""
        if scope:
            scope.unresolved.discard(digest)
        item = _describe(name, raw, scoped=scope is not None or detailed, quote=quote)
        if detailed:
            item["sourceId"] = digest
            item["sourceAvailable"] = source is not None
        if kind and item["kind"] != kind:
            if archive is not None and source is None:
                # The name alone cannot rule out a meeting when the original was lost.
                archive.unknown_kind_count += 1
            continue
        if scope:
            line = scope.match_line(digest, original, reviewed.get(digest), raw)
            if line is None:
                continue
            item["sourceId"] = digest
            item["scopeLine"] = line
        stamp, basis = arrivals.get(digest, (None, None))
        if stamp:
            item["dateSource"] = f"Sources/Arrivals/{digest}.md"
        elif current is not None and current in external_dates and _same_arrival(
            inbox_core.receipt_path(root, digest), current.relative_to(root), external_dates[current],
        ):
            stamp, basis = external_dates[current], "folder"
            item["dateSource"] = current.relative_to(root).as_posix()
        item["day"] = stamp.date().isoformat() if stamp else None
        if stamp:
            item["receivedAt"] = stamp.isoformat()
            item["dateBasis"] = basis
        if source:
            item["path"] = source.relative_to(root).as_posix()
            if originals.get(digest):
                item["originalPath"] = item["path"]
                route = "/original/" if source.suffix.lower() in EXTENSIONS else "/attachment/"
                item["href"] = route + digest
            elif source.suffix.lower() in EXTENSIONS:
                item["href"] = "#inbox?" + urlencode({"path": item["path"]})
        yield item


def _check_attachment_links(root: Path, items: Iterable[_Material]) -> None:
    for item in items:
        if not item.get("href", "").startswith("/attachment/"):
            continue
        try:
            path = storage.inside_vault(root, item["originalPath"])
            if path.is_file() and _digest(path) == path.stem:
                continue
        except (OSError, ValueError):
            pass
        # A registered arrival remains in the calendar even if its file changed.
        item.pop("originalPath", None)
        item.pop("path", None)
        item.pop("href", None)


def _summary(
    rows: list[_Material], scope: ArrivalScope | None, *, compact: bool = False,
) -> dict[str, Any]:
    """The day and page filters never change these maxima or coverage counts."""
    newest = next((r.get("meetingDate") for r in rows if r.get("meetingDate")), None)
    meetings = [r for r in rows if newest and r.get("meetingDate") == newest]
    timed = [(datetime.fromisoformat(r["receivedAt"]), r) for r in rows if "receivedAt" in r]
    latest = max((stamp for stamp, _ in timed), default=None)
    arrivals = [r for stamp, r in timed if stamp == latest]
    result: dict[str, Any] = {
        "undatedCount": len(rows) - len(timed),
        "latestMeeting": meetings[0] if meetings else None,
    }
    if scope:
        result["scope"] = scope.summary(len(rows))
    for field, values in (("latestMeetings", meetings), ("latestArrivals", arrivals)):
        if compact:
            key = "meetingDate" if field == "latestMeetings" else "receivedAt"
            result[field] = [{"sourceId": row["sourceId"], key: row.get(key)} for row in values[:3]]
        else:
            result[field] = values[:3]
        result[field + "Total"] = len(values)
        result[field + "Truncated"] = len(values) > 3
        if len(values) > 3:
            result["latestTiesHint"] = (
                "Follow nextOffset without day to see all tied materials." if compact else
                "Page all days with the same scope and kind, then page each day (day='undated' for null). "
                "Compare meetingDate by date and receivedAt by instant including the UTC offset."
            )
    return result


def _in_range(value: str | None, start: str | None, end: str | None) -> bool | None:
    if start is None and end is None:
        return True
    if value is None:
        return None
    return (start is None or value >= start) and (end is None or value <= end)


@dataclass(frozen=True)
class _MaterialQuery:
    kind: str | None
    day: str | None
    received_from: str | None
    received_to: str | None
    meeting_from: str | None
    meeting_to: str | None
    resume: bool
    view: str | None

    @property
    def has_range(self) -> bool:
        return any(v is not None for v in (
            self.received_from, self.received_to, self.meeting_from, self.meeting_to,
        ))

    def validate(self, materials: bool) -> None:
        if type(self.resume) is not bool:
            raise ValueError("Параметр resume должен быть логическим.")
        if self.view is not None:
            if not materials or self.view not in ("boundary", "table"):
                raise ValueError("Для arrival_view укажите table или boundary и materials=true.")
            if self.view == "boundary" and (self.kind != "meeting" or self.day is not None or self.has_range):
                raise ValueError("Для boundary укажите kind=meeting без day и диапазонов дат.")
            if self.view == "table" and self.resume:
                raise ValueError("Для table уберите resume. Для продолжения загрузки используйте boundary.")
        if (self.has_range or self.resume) and not materials:
            raise ValueError("Для диапазонов дат и resume укажите materials=true.")
        if self.day is not None and (self.received_from is not None or self.received_to is not None):
            raise ValueError("Укажите либо day, либо диапазон поступления received_from/received_to.")
        if (self.meeting_from is not None or self.meeting_to is not None) and self.kind != "meeting":
            raise ValueError("Для meeting_from/meeting_to укажите kind=meeting.")
        if self.resume and self.kind not in (None, "meeting"):
            raise ValueError("Для resume укажите kind=meeting или опустите kind.")
        for start, end in ((self.received_from, self.received_to), (self.meeting_from, self.meeting_to)):
            if any(v is not None and storage.iso_date(v) is None for v in (start, end)):
                raise ValueError("Укажите границы диапазона в формате ГГГГ-ММ-ДД.")
            if start and end and start > end:
                raise ValueError("Начало диапазона не может быть позже его конца.")

    def select(
        self, rows: list[_Material], scope: ArrivalScope | None,
    ) -> tuple[list[_Material], list[_Material], dict[str, Any]]:
        # _materials already deduplicates by sourceId across the queue and archive.
        selected = []
        unknown = []
        for row in rows:
            receipt: bool | None
            if self.day == _UNDATED:
                receipt = row["day"] is None
            else:
                receipt = _in_range(row["day"], self.day or self.received_from, self.day or self.received_to)
            meeting = _in_range(row.get("meetingDate"), self.meeting_from, self.meeting_to)
            if receipt is False or meeting is False:
                continue  # A known mismatch settles the result even if the other date is missing.
            if receipt is None or meeting is None:
                unknown.append(row)
            else:
                selected.append(row)
        filters = {
            "direction": scope.direction if scope else None, "project_id": scope.project_id if scope else None,
            "kind": self.kind, "day": self.day, "received_from": self.received_from, "received_to": self.received_to,
            "meeting_from": self.meeting_from, "meeting_to": self.meeting_to,
        }
        return selected, unknown, {
            "filters": {k: v for k, v in filters.items() if v is not None},
            "unit": "sourceId", "total": len(selected), "kinds": dict(Counter(r["kind"] for r in selected)),
            "unknownCount": len(unknown),
        }


def _resume_hint(summary: dict[str, Any], *, unknown_kind: bool) -> dict[str, Any]:
    """Conditional dates, never an assertion that the last meeting day is complete."""
    latest = summary["latestMeeting"] or {}
    anchor = storage.iso_date(latest.get("meetingDate"))
    following = anchor + timedelta(days=1) if anchor and anchor < date.max else None
    hint = {
        "sourceId": latest.get("sourceId"), "meetingDateLine": latest.get("meetingDateLine"),
        "dayComplete": None, "ifComplete": following.isoformat() if following else None,
        "ifUnverified": latest.get("meetingDate"), "checkDuplicates": True,
    }
    coverage = summary["coverage"]
    if (unknown_kind or summary.get("scope", {}).get("unknownCount") or coverage["meetingsWithoutDate"]
            or coverage["unavailableCount"] or summary["undatedCount"] or summary["vaultArchive"]["withoutEitherRecord"]):
        hint["earlierGapsPossible"] = True
    return hint


def _material_page(
    rows: list[_Material], scope: ArrivalScope | None, archive: _Archive, query: _MaterialQuery,
    offset: int, limit: int, cutoff: datetime | None,
) -> dict[str, Any]:
    """Summarise the selected population, then page by absolute receipt time."""
    stamps = {r["sourceId"]: datetime.fromisoformat(r["receivedAt"]) for r in rows if "receivedAt" in r}
    for item in rows:
        item.pop("href", None)
        if "originalPath" in item:
            item.pop("path", None)
        if cutoff:
            stamp = stamps.get(item["sourceId"])
            item["receivedByCutoff"] = stamp <= cutoff if stamp is not None else None
    result = _summary(rows, scope, compact=True)
    days = {row["day"] for row in rows if row["day"]}
    result["coverage"] = {
        "count": len(rows), "firstDay": min(days, default=None), "lastDay": max(days, default=None),
        "dayCount": len(days), "kinds": dict(Counter(r["kind"] for r in rows)),
        "unavailableCount": sum(not r["sourceAvailable"] for r in rows),
        "meetingsWithoutDate": sum(r["kind"] == "meeting" and "meetingDate" not in r for r in rows),
    }
    result["vaultArchive"] = archive.counts
    result["limits"] = (
        "Registered Inbox materials only. Vault archive counts cover all direct content IDs before filters. "
        "Receipt does not establish authorship, a complete day, knowledge, or availability of derived versions."
    )
    if cutoff:
        result["asOf"] = cutoff.isoformat()
    earliest = datetime.min.replace(tzinfo=timezone.utc)
    rows.sort(key=lambda r: (r["sourceId"] in stamps, stamps.get(r["sourceId"], earliest)), reverse=True)
    if query.view and archive.unknown_kind_count:
        result["coverage"]["unclassifiedCount"] = archive.unknown_kind_count
    if query.resume or query.view == "boundary":
        result["resume"] = _resume_hint(result, unknown_kind=bool(archive.unknown_kind_count))
    if query.view == "boundary":
        return views.boundary_page(result, rows, stamps, offset, limit)
    if query.view == "table" or query.has_range or (query.resume and query.day):
        selected, unknown, result["selection"] = query.select(rows, scope)
        if query.view == "table":
            return views.table_page(result, selected, unknown, offset, limit)
        if "latestTiesHint" in result:
            result["latestTiesHint"] = "Keep scope and kind, remove all date filters and page from offset 0."
    else:
        selected = [r for r in rows if not query.day or (r["day"] or _UNDATED) == query.day]
    result.update(total=len(selected), offset=offset, items=[], truncated=False)
    # Reserve room for a cursor, never abbreviate a source path or identifier.
    size = len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode())
    for item in selected[offset:offset + limit]:
        size += len(json.dumps(item, ensure_ascii=False, separators=(",", ":")).encode()) + 1
        if result["items"] and size > 8450:
            result["budgetTruncated"] = True
            break
        result["items"].append(item)
    end = offset + len(result["items"])
    if end < len(selected):
        result.update(truncated=True, nextOffset=end)
    return result


def inbox_activity(
    root: Path | str, *, kind: str | None = None, day: str | None = None, limit: int | None = None, offset: int = 0,
    direction: str | None = None, project_id: str | None = None, materials: bool = False, as_of: str | None = None,
    received_from: str | None = None, received_to: str | None = None,
    meeting_from: str | None = None, meeting_to: str | None = None, resume: bool = False,
    arrival_view: str | None = None, direction_title: str | None = None, project_title: str | None = None,
) -> dict[str, Any]:
    if type(materials) is not bool or (as_of is not None and not materials):
        raise ValueError("Параметр materials должен быть логическим. Для as_of укажите materials=true.")
    cutoff = parse_cutoff(as_of)
    if limit is None:
        limit = 1 if resume else (10 if materials else 3)
        if arrival_view:
            limit = 20
    if kind and kind not in KINDS:
        raise ValueError("Неизвестный вид входящего.")
    query = _MaterialQuery(kind, day, received_from, received_to, meeting_from, meeting_to, resume, arrival_view)
    query.validate(materials)
    title = None
    if direction_title is not None or project_title is not None:
        if not arrival_view:
            raise ValueError("Для direction_title или project_title укажите arrival_view и materials=true.")
        if direction is not None or project_id is not None or (direction_title is not None and project_title is not None):
            raise ValueError("Укажите одно название направления или проекта без других параметров области.")
        value = direction_title if direction_title is not None else project_title
        if not isinstance(value, str) or not value.strip():
            raise ValueError("Укажите непустое название направления или проекта.")
        title = ("direction" if direction_title is not None else "project", value.strip().casefold())
    if day and day != _UNDATED and storage.iso_date(day) is None:
        raise ValueError("Укажите день в формате ГГГГ-ММ-ДД или undated.")
    if not 1 <= limit <= 100 or offset < 0:
        raise ValueError("Укажите от 1 до 100 результатов и неотрицательное смещение.")
    root = Path(root).resolve()
    with storage.vault_lock(root, write=False):
        scope = None
        if direction is not None or project_id is not None or title:
            scope = ArrivalScope(root, direction, project_id, title=title)
        archive = _Archive(counts={})
        rows = list(_materials(root, kind, scope, archive if materials else None, quote=arrival_view is not None))
        # The first examples include the newest dated meeting, even in a bulk upload.
        rows.sort(key=lambda r: (r["title"].casefold(), r.get("sourceId", "")))
        rows.sort(key=lambda r: r.get("meetingDate", ""), reverse=True)
        if day and not materials:
            page = brief.page((r for r in rows if (r["day"] or _UNDATED) == day), limit, offset)
            if scope:
                page.update(_summary(rows, scope))
            else:
                _check_attachment_links(root, page["items"])
            return page
    if materials:
        return _material_page(rows, scope, archive, query, offset, limit, cutoff)
    days: defaultdict[str, list[_Material]] = defaultdict(list)
    for item in rows:
        days[item["day"] or ""].append(item)
    result = brief.page(({"day": key or None, "count": len(days[key]),
                          "kinds": dict(Counter(r["kind"] for r in days[key]).most_common()),
                          "example": days[key][0]["title"]}
                         for key in sorted(days, reverse=True)), limit, offset)
    if scope:
        result.update(_summary(rows, scope))
    else:
        result["latestMeeting"] = next((row for row in rows if row.get("meetingDate")), None)
    return result
