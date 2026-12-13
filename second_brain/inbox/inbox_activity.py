"""Arrival dates and a compact, source-linked history of distinct Inbox materials."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from functools import lru_cache
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Iterable, Iterator, TypedDict
from urllib.parse import urlencode

from . import inbox_core
from ..core import brief, state_store, storage
from .arrival_scope import ArrivalScope
from .inbox_core import EXTENSIONS, ARCHIVE_SUFFIX, file_digest


KINDS = ("meeting", "report", "thread", "recipe", "image", "attachment", "other")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
_DATE = re.compile(r"(?<!\d)(\d{1,2}) (" + "|".join(_MONTHS) + r") (\d{4})(?!\d)")
_MEETING_DATE_PREFIX = re.compile(
    r'^(?:транскрипция записи\s*(?:["«].*["»]\s*)?|.{0,30}начало встречи \(календарь\):\s*)', re.I)
_PATTERNS = (
    ("thread", r"\b(?:тред\w*|перепис\w*|thread|чат)\b"),
    ("meeting", r"\b(?:созвон\w*|синк\w*|план[её]рк\w*|транскрип\w*|расшифровк\w*|протокол\w*|встреч[аиу]|transcript|meeting|sync)\b"),
    ("report", r"\b(?:отч[её]т\w*|дайджест\w*|report|digest)\b"),
    ("recipe", r"\b(?:рецепт\w*|формул[аыу]|recipe)\b"),
)
_UNDATED = "undated"


class _Description(TypedDict):
    title: str
    kind: str


class _Material(_Description, total=False):
    sourceId: str
    scopeLine: int
    meetingDate: str
    meetingDateLine: int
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
    if not _DIGEST.fullmatch(digest):
        raise ValueError("Некорректный SHA-256 входящего.")
    if basis == "capture" and storage.inside_vault(root, f"Sources/Processed/{digest}.md").is_file():
        return  # A new upload cannot date an earlier review, including an unfinished one.
    folder = storage.inside_vault(root, "Sources/Arrivals")
    folder.mkdir(parents=True, exist_ok=True)
    record = storage.inside_vault(folder, digest + ".md")
    if record.exists():
        return
    received_at = received_at or datetime.now().astimezone()
    body = ("---\ntype: inbox_arrival\nschema_version: 1\n"
            f'source_id: "{digest}"\ninbox_path: {json.dumps(path, ensure_ascii=False)}\n'
            f'received_at: "{received_at.isoformat(timespec="seconds")}"\ndate_basis: {basis}\n---\n')
    storage.replace_bytes(record, None, body.encode())


def remember_inbox_date(root: Path, incoming: Path, digest: str) -> None:
    """Preserve a known folder-arrival date before the queue copy is moved."""
    if storage.inside_vault(root, f"Sources/Arrivals/{digest}.md").exists():
        return
    stamp = _folder_dates([incoming]).get(incoming)
    receipt = storage.inside_vault(root, f"Sources/Processed/{digest}.md")
    if stamp and _same_arrival(receipt, incoming.relative_to(root), stamp):
        record_arrival(root, incoming.relative_to(root).as_posix(), digest, received_at=stamp, basis="folder")


def read_metadata(path: Path) -> dict[str, str]:
    values = {}
    for row in storage.read_header(path).decode().splitlines()[1:-1]:
        field, _, value = row.partition(":")
        if field in {"type", "source_id", "inbox_path", "received_at", "date_basis"}:
            values[field] = storage.parse_scalar(value)
    return values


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
    for path in sorted(folder.glob("*.md")):
        if known is not None and _DIGEST.fullmatch(path.stem):
            known.add(path.stem)
        if path.is_symlink() or not _DIGEST.fullmatch(path.stem) or not path.is_file():
            continue
        try:
            values = read_metadata(path)
            if values.get("type") != kind or values.get("source_id") != path.stem:
                continue
            name = Path(values["inbox_path"])
            if name.parts[:1] != ("Inbox",) or len(name.parts) < 2 or any(p.startswith(".") for p in name.parts):
                continue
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


def _kind(name: Path, heading: str) -> str:
    def detect(text: str) -> str | None:
        for kind, pattern in _PATTERNS:
            if re.search(pattern, text, re.I):
                return kind
        return None

    # A transcript export identifies itself even when saved under its meeting topic.
    if re.match(r"^транскрипция записи\b", heading, re.I):
        return "meeting"
    named = detect(name.stem.replace("_", " "))
    if named:
        return named
    heading_kind = detect(heading)
    if heading_kind:
        return heading_kind
    if name.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".heic", ".gif", ".tif", ".tiff"}:
        return "image"
    return "other" if name.suffix.lower() in EXTENSIONS else "attachment"


def _content(source: Path | None, digest: str, *, verify: bool) -> bytes:
    """Verify before classifying. A changed heading could itself change the kind."""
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


def _describe(name: Path, raw: bytes, *, scoped: bool) -> _Material:
    lines = raw[:4096].decode("utf-8-sig", errors="replace").splitlines()
    lines = [line.strip(" #*\t") for line in lines]
    heading = next((line for line in lines if line), "")[:300]
    kind = _kind(name, heading)
    details: _Material = {"title": name.name, "kind": kind}
    if kind == "meeting":
        for number, line in enumerate(lines[:8], 1):
            prefix = _MEETING_DATE_PREFIX.match(line)
            if not prefix:
                continue
            match = _DATE.match(line.lower(), prefix.end())
            if match:
                try:
                    details["meetingDate"] = date(int(match[3]), _MONTHS.index(match[2]) + 1, int(match[1])).isoformat()
                    if scoped:
                        details["meetingDateLine"] = number
                    break
                except ValueError:
                    continue
    return details


def _materials(
    root: Path, kind: str | None, scope: ArrivalScope | None, archive: dict[str, int] | None = None,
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
        try:
            stamp_text = fields["received_at"]
            if (scope or detailed) and stamp_text.endswith("Z"):  # Python 3.9 expects an explicit UTC offset.
                stamp_text = stamp_text[:-1] + "+00:00"
            received = datetime.fromisoformat(stamp_text)
            if received.utcoffset() is None:
                continue
        except (KeyError, ValueError, TypeError):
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
        if path.stem in reviewed or (detailed and path.stem in arrivals):
            # A duplicate or unsafe original cannot provide a unique document link.
            unique = path.stem not in originals and not path.is_symlink() and path.is_file()
            originals[path.stem] = path if unique else None
    if archive is not None:
        # Count content-addressed IDs directly under Sources/Originals, independent
        # of filters. No project, kind or timing can be inferred for a lost header.
        archive.update(originalIds=len(archived_ids), withoutArrival=len(archived_ids - arrivals.keys()),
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
            if detailed and not scope and original and _digest(original) != digest:
                raise ValueError("Архивный оригинал изменился.")
            raw = _content(source, digest, verify=scope is not None and original is not None)
        except (OSError, ValueError) as error:
            if scope:
                scope.unresolved.add(digest)
                continue
            if not detailed:
                if isinstance(error, FileNotFoundError):
                    continue
                raise
            # Keep the registration, but do not attribute any content or path to it.
            source, raw = None, b""
        if scope:
            scope.unresolved.discard(digest)
        item = _describe(name, raw, scoped=scope is not None or detailed)
        if detailed:
            item["sourceId"] = digest
            item["sourceAvailable"] = source is not None
        if kind and item["kind"] != kind:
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
            item["receivedAt"] = stamp.isoformat(timespec="auto" if scope or detailed else "seconds")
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


def _cutoff(value: str | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str) and re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])", value,
    ):
        try:
            return datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
        except ValueError:
            pass
    raise ValueError("Укажите as_of с датой, временем и смещением UTC, например 2026-05-01T10:00:00+03:00.")


def _material_page(
    rows: list[_Material], scope: ArrivalScope | None, archive: dict[str, int], day: str | None,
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
    result["vaultArchive"] = archive
    result["limits"] = (
        "Registered Inbox materials only. Vault archive counts cover all direct content IDs before filters. "
        "Receipt does not establish authorship, a complete day, knowledge, or availability of derived versions."
    )
    if cutoff:
        result["asOf"] = cutoff.isoformat()
    earliest = datetime.min.replace(tzinfo=timezone.utc)
    rows.sort(key=lambda r: (r["sourceId"] in stamps, stamps.get(r["sourceId"], earliest)), reverse=True)
    selected = [r for r in rows if not day or (r["day"] or _UNDATED) == day]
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
) -> dict[str, Any]:
    if type(materials) is not bool or (as_of is not None and not materials):
        raise ValueError("Параметр materials должен быть логическим. Для as_of укажите materials=true.")
    cutoff = _cutoff(as_of)
    if limit is None:
        limit = 10 if materials else 3
    if kind and kind not in KINDS:
        raise ValueError("Неизвестный вид входящего.")
    if day and day != _UNDATED:
        try:
            if date.fromisoformat(day).isoformat() != day:
                raise ValueError
        except ValueError:
            raise ValueError("Укажите день в формате ГГГГ-ММ-ДД или undated.") from None
    if not 1 <= limit <= 100 or offset < 0:
        raise ValueError("Укажите от 1 до 100 результатов и неотрицательное смещение.")
    root = Path(root).resolve()
    with storage.vault_lock(root, write=False):
        scope = ArrivalScope(root, direction, project_id) if direction is not None or project_id is not None else None
        archive: dict[str, int] = {}
        rows = list(_materials(root, kind, scope, archive if materials else None))
    # The first examples include the newest dated meeting, even in a bulk upload.
    rows.sort(key=lambda r: (r["title"].casefold(), r.get("sourceId", "")))
    rows.sort(key=lambda r: r.get("meetingDate", ""), reverse=True)
    if materials:
        return _material_page(rows, scope, archive, day, offset, limit, cutoff)
    summary = _summary(rows, scope) if scope else {}
    if day:
        return {**brief.page((r for r in rows if (r["day"] or _UNDATED) == day), limit, offset), **summary}
    days: defaultdict[str, list[_Material]] = defaultdict(list)
    for item in rows:
        days[item["day"] or ""].append(item)
    result = brief.page(({"day": key or None, "count": len(days[key]),
                          "kinds": dict(Counter(r["kind"] for r in days[key]).most_common()),
                          "example": days[key][0]["title"]}
                         for key in sorted(days, reverse=True)), limit, offset)
    if scope:
        result.update(summary)
    else:
        result["latestMeeting"] = next((row for row in rows if row.get("meetingDate")), None)
    return result
