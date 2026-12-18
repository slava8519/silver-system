"""Build a closed cycle's date snapshot and its independently sourced weekly events."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from typing import TypedDict, cast
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path, PurePosixPath
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..core import linked_facts, state_store, storage
from ..project_records.api import archived_events, resolve_event_source
from ..core import project_layout
from ..core.types import Record
from ..core.citations import line_ref
from ..core.evidence import verify_sources
from ..planning.api import TASK_SCALARS, Planning, changes_for, closed_metadata, owner_basis, read_gantt_entries, schedule_history, source_keys, validate_due
from ..core.plan_transaction import previous_versions


_DATE_LABELS = (("start", "плановое начало"), ("due", "согласованный срок"),
                ("forecast", "прогноз"), ("completed", "факт завершения"))


class WeeklySource(TypedDict, total=False):
    kind: str
    path: str
    line: int
    href: str
    quote: str
    planId: str
    taskId: str
    id: str
    ref: str
    section: str
    archivePlan: str
    sectionState: str
    unavailable: bool


class WeeklyWarning(TypedDict):
    text: str
    sources: list[WeeklySource]


class WeeklyFact(WeeklyWarning, total=False):
    kind: str
    title: str
    taskId: str | None
    recordId: str
    factId: str
    recordType: str
    directionId: str | None
    directionTitle: str | None
    date: str
    missing: bool
    dates: dict[str, str | None]


class WeeklyEvidence(TypedDict):
    planId: str
    planTitle: str
    planPath: str
    closedAt: str
    start: str
    end: str
    timezone: str
    eventCount: int
    distinctFactCount: int | None
    facts: list[WeeklyFact]
    warnings: list[WeeklyWarning]


class SnapshotRow(TypedDict, total=False):
    id: str
    title: str
    kind: str
    path: str
    revision: str
    direction: str
    directionTitle: str
    snapshotLine: int
    missing: bool
    completed: str
    start: str
    due: str
    forecast: str


class Snapshot(TypedDict):
    status: str
    id: str
    path: str
    items: list[SnapshotRow]


class Event(TypedDict):
    id: str
    date: str
    text: str
    sources: list[Mapping[str, object]]


class Change(TypedDict):
    updated: str
    date: str
    before: str
    after: str
    beforeDate: str
    sources: list[Mapping[str, object]]
    beforeSources: list[Mapping[str, object]]


Cutoff = tuple[datetime, bool]
TaskLocation = tuple[Record, str]


def review_period(closed: datetime, start: str | None, end: str | None, timezone_name: str) -> tuple[str, str]:
    try:
        zone = timezone.utc if timezone_name == "UTC" else ZoneInfo(timezone_name)
    except (ValueError, TypeError, ZoneInfoNotFoundError) as error:
        raise ValueError("Укажите часовой пояс, например Europe/Minsk или UTC.") from error
    close_day = closed.astimezone(zone).date()
    start, end = validate_due(start), validate_due(end)
    last = date.fromisoformat(end) if end is not None else close_day
    first = date.fromisoformat(start) if start is not None else last - timedelta(days=6)
    if not 0 <= (last - first).days <= 6 or last > close_day:
        raise ValueError("Выберите от одного до семи дней до даты закрытия включительно.")
    return first.isoformat(), last.isoformat()


def _task_records(planning: Planning, rows: list[SnapshotRow]) -> tuple[dict[str, TaskLocation], dict[str, str]]:
    """Usually only the snapshot's named task files are needed. Follow renames by ID."""
    pending = previous_versions(planning.root)
    records: dict[str, TaskLocation] = {}
    problems: dict[str, str] = {}
    moved: set[str] = set()

    def problem(path: Path, error: Exception) -> str:
        relative = path.relative_to(planning.root).as_posix()
        return str(error).replace(str(path), relative) if str(path) in str(error) else f"{relative} — {error}"

    for row in rows:
        if not row.get("path") or not row.get("revision"):
            continue
        relative = PurePosixPath(row["path"])
        if relative.parts[:1] != ("Tasks",) or ".." in relative.parts or relative.suffix.lower() != ".md":
            raise ValueError("Проверьте путь к работе в снимке.")
        path = planning.root / relative
        try:
            path = storage.inside_vault(planning.root, relative)
            if path.is_file() or path in pending:
                raw = storage.read_version(path, pending)
                record, _ = storage.parse_record(path, raw, kinds=("task",), optional_scalars=TASK_SCALARS)
                state_store.apply_revision(planning.root, record)
                if record["id"] == row["id"]:
                    records[row["id"]] = record, relative.as_posix()
                    continue
        except storage.UnmanagedMarkdown:
            pass
        except (ValueError, OSError) as error:
            problems[row["id"]] = problem(path, error)
        moved.add(row["id"])
    if moved:
        def unreadable(path: Path, error: Exception) -> None:
            try:
                header = storage.read_header(path)
            except (ValueError, OSError):
                return
            for identifier in moved:
                if storage.header_has(header, b"id:", identifier):
                    problems[identifier] = problem(path, error)

        for path, _, record, _ in planning.read_entries("task", moved, on_error=unreadable):
            records[record["id"]] = record, path.relative_to(planning.root).as_posix()
    return records, problems


def _recorded(updated: str | None, cutoff: Cutoff, unchanged: bool = False) -> bool | None:
    """True before closure, False afterwards, None for a legacy timestamp with an unresolved tie."""
    if not updated:
        return None
    stamp = datetime.fromisoformat(updated)
    closed, precise = cutoff
    if stamp.tzinfo is None:
        raise ValueError("В истории события не указан часовой пояс.")
    if stamp.replace(microsecond=0) == closed.replace(microsecond=0) and (not precise or "." not in updated):
        return True if unchanged else None
    return stamp <= closed


def _as_of_events(record: Record, cutoff: Cutoff, unchanged: bool, start: str, end: str, title: str,
                  warnings: list[str], *, root: Path | None = None) -> Iterator[Event]:
    lines = record["body"].splitlines(keepends=True)
    live = {e["id"]: e for e, _, _ in read_gantt_entries(lines, "latest", base=record["body_start"], record=record, root=root)}
    histories: dict[str, list[Change]] = {}
    for change in changes_for(record, lines, root=root):
        if change.get("field") == "latest" and change.get("entryId"):
            histories.setdefault(change["entryId"], []).append(
                Change(updated=change["updated"], date=change["date"], before=change.get("before", ""),
                       after=change["after"], beforeDate=change.get("beforeDate", ""),
                       sources=change["sources"], beforeSources=change.get("beforeSources", [])))
    for identifier in dict.fromkeys([*live, *histories]):
        event = live.get(identifier)
        position = _recorded(event.get("updated"), cutoff, unchanged) if event else None
        if position is True and event:
            yield {"id": identifier, "date": event["date"], "text": event["text"], "sources": event["sources"]}
            continue
        history = histories.get(identifier, [])
        prior = following = None
        for previous in history:
            known = _recorded(previous.get("updated"), cutoff, unchanged)
            if known is False:
                following = previous
                break
            prior = previous if known is True else None
        # At a managed edit the history contains both texts, dates and sources. Match both
        # sides of the boundary so a hand-edited or removed version isn't silently restored.
        if (event and position is False and prior and following and prior["after"] == following["before"]
                and prior["date"] == following["beforeDate"]
                and source_keys(prior["sources"]) == source_keys(following["beforeSources"])):
            yield {"id": identifier, "date": prior["date"], "text": prior["after"], "sources": prior["sources"]}
        elif (not event or position is None or prior or (following and following.get("before"))) and any(
                start <= (change.get("date") or "") <= end for change in history):
            warnings.append(f'«{title}» — версию события при закрытии нужно сверить по истории карточки.')


def _sources(root: Path, refs: Sequence[Mapping[str, object]]) -> list[WeeklySource]:
    # Resolved citations carry no planId/taskId. Those keys belong to snapshot rows.
    return [cast(WeeklySource, {**resolve_event_source(root, ref, bind_section=False), "kind": "source"})
            for ref in refs]


def _snapshot_fact(plan_id: str, plan_path: str, row: SnapshotRow) -> WeeklyFact:
    title = row.get("title") or row["id"]
    ident = quote(row["id"], safe="")
    target = f"/#plan/{quote(plan_id, safe='')}?task={ident}"
    citation: WeeklySource = {"kind": "snapshot", "path": plan_path, "line": row["snapshotLine"], "href": target,
                "planId": plan_id, "taskId": row["id"]}
    dates = {"start": row.get("start"), "due": row.get("due"),
             "forecast": row.get("forecast"), "completed": row.get("completed")}
    details = [f"{label} {dates[key]}" for key, label in _DATE_LABELS if dates[key]]
    if row.get("missing"):
        description = "при закрытии карточка отсутствовала"
    elif not details:
        description = "в снимке даты не указаны"
    else:
        if dates["forecast"] and dates["due"] and dates["forecast"] > dates["due"]:
            days = (date.fromisoformat(dates["forecast"]) - date.fromisoformat(dates["due"])).days
            details.append(f"прогноз позже срока на {days} дн.")
        if not dates["completed"]:
            details.append("факт завершения не записан")
        description = ", ".join(details)
    subject = ("Веха " if row.get("kind") == "milestone" else "") + f"«{title}»"
    return {"kind": "snapshot", "taskId": row["id"], "title": title, "directionId": row.get("direction"),
            "directionTitle": row.get("directionTitle"), "missing": bool(row.get("missing")),
            "dates": dates, "text": f"{subject} — {description}.", "sources": [citation]}


def _state_reason_line(raw: bytes, revision: str) -> tuple[int, str] | None:
    lines = raw.decode("utf-8").splitlines()
    needle = f'"revision": {json.dumps(revision, ensure_ascii=False)}'
    for index, text in enumerate(lines):
        if needle not in text:
            continue
        indent = text[:len(text) - len(text.lstrip())]
        if len(indent) >= 2:
            brace = indent[:-2]
            start = index
            while start > 0 and not lines[start].startswith(brace + "{"):
                start -= 1
            end = index
            while end + 1 < len(lines) and not lines[end].startswith(brace + "}"):
                end += 1
            for pos in range(start, end + 1):
                if lines[pos].startswith(indent + '"reason": '):
                    return pos + 1, lines[pos]
        return index + 1, text
    return None


def _events(row: SnapshotRow, current: TaskLocation | None, cutoff: Cutoff, start: str, end: str,
            snapshot: WeeklyFact, root: Path, warnings: list[str], links: Mapping[str, Mapping[str, str]]) -> Iterator[WeeklyFact]:
    completion = row.get("completed")
    in_period = completion and start <= completion <= end
    title = snapshot["title"]
    def finding(day: str, text: str, refs: list[WeeklySource]) -> WeeklyFact:
        return {"taskId": snapshot["taskId"], "title": title, "directionId": snapshot["directionId"],
                "directionTitle": snapshot["directionTitle"], "kind": "event", "date": day, "text": text, "sources": refs}
    if not current:
        if row.get("revision") and not row.get("missing"):
            warnings.append(f'«{title}» — карточка событий недоступна.')
        return
    record, path = current
    unchanged = record["revision"] == row["revision"]
    for event in _as_of_events(record, cutoff, unchanged, start, end, title, warnings, root=root):
        day = event.get("date")
        if not day or not start <= day <= end:
            continue
        if not event["sources"]:
            warnings.append(f'«{title}», {day} — у события нет проверяемой ссылки на запись.')
            continue
        try:
            sources = _sources(root, event["sources"])
        except (ValueError, OSError):
            warnings.append(f'«{title}», {day} — исходная строка события требует сверки.')
            continue
        fact = finding(day, event["text"], sources)
        link = links.get(event["id"])
        if link:
            if linked_facts.closed_binding(event, link["factId"]) != link:
                warnings.append(f'«{title}», {day} — запись отличается от версии при закрытии.')
                continue
            fact["factId"] = link["factId"]
        yield fact
    if not in_period or not completion:
        return
    history = [change for change in schedule_history(record, path, root=root) if change["field"] == "completed"
               and _recorded(change["updated"], cutoff, unchanged)]
    if not history or history[-1]["after"] != completion:
        warnings.append(f'«{title}» — основание даты завершения при закрытии требует сверки.')
        return
    change = history[-1]
    confirmed = owner_basis(change)
    completion_sources = list(snapshot["sources"])
    try:
        sources = _sources(root, change["sources"])
        if not confirmed:
            verify_sources(root, sources, allow_originals=True, completion_date=completion)
        completion_sources.extend(sources)
    except (ValueError, OSError):
        # A manual reason can quote the unavailable original verbatim.
        warnings.append(f'«{title}» — исходная запись о завершении требует сверки.')
        return
    if confirmed:
        number = change["line"]
        if number > 0:
            digest = line_ref(record["body"].splitlines()[number - record["body_start"]])
            href = f"/source/{quote(row['id'], safe='')}?kind=task&line={number}&ref={digest}#cited-line"
            completion_sources.append({"kind": "source", "path": path, "line": number,
                                       "quote": change["reason"], "href": href})
        else:
            state_raw = state_store.read_bytes(root, "task", record["id"])
            located = _state_reason_line(state_raw, change["revision"]) if state_raw is not None else None
            if located is not None:
                number, line_text = located
                state_rel = state_store.relative_path(root, "task", record["id"])
                digest = line_ref(line_text)
                href = f"/source/{quote(row['id'], safe='')}?kind=task&line={number}&ref={digest}&state=1#cited-line"
                completion_sources.append({"kind": "source", "path": state_rel, "line": number,
                                           "quote": change["reason"], "href": href})
            else:
                number = record["field_lines"]["completed"]
                raw_lines = (root / path).read_text(encoding="utf-8").splitlines()
                digest = line_ref(raw_lines[number - 1])
                href = f"/source/{quote(row['id'], safe='')}?kind=task&line={number}&ref={digest}#cited-line"
                completion_sources.append({"kind": "source", "path": path, "line": number,
                                           "quote": change["reason"], "href": href})
    yield finding(completion, f"Подтверждено завершение работы «{title}».", completion_sources)


def _stream_card_events(root: Path, direction_ids: set[str], cutoff: Cutoff, start: str, end: str,
                        warnings: list[WeeklyWarning], links: Mapping[str, Mapping[str, Mapping[str, str]]]) -> list[WeeklyFact]:
    """Collect independently sourced direction and project events recorded before cycle closure."""
    if not direction_ids:
        return []
    directions = {}
    cards = []
    for path, record in storage.iter_records(root, direction_ids=direction_ids):
        if record["type"] == "direction" and record["id"] in direction_ids:
            directions[record["id"]] = record["title"]
            cards.append((path, record, record["id"]))
        elif record["type"] == "project" and record["direction"] and record["direction"] in direction_ids:
            cards.append((path, record, record["direction"]))
    results: list[WeeklyFact] = []
    for path, record, dir_id in cards:
        dir_title = directions.get(dir_id)
        try:
            _, entries, _ = project_layout.parse_layout(record, root=root)
        except ValueError:
            continue
        raw_events = [entry for entry, _, _ in entries if entry["field"] == "event" and entry["text"]]
        raw_events.extend(archived_events(root, path, record, start=start, end=end))
        for event in raw_events:
            day = event.get("date")
            if not day or not start <= day <= end:
                continue
            if not event.get("sources"):
                continue
            if _recorded(event.get("updated"), cutoff, unchanged=False) is not True:
                continue
            try:
                sources = _sources(root, event["sources"])
            except (ValueError, OSError):
                warnings.append({
                    "text": f'«{record["title"]}», {day} — исходная строка события требует сверки.',
                    "sources": [{"kind": "source", "path": path.relative_to(root).as_posix(),
                                 "line": event["line"], "href": f"/#record/{quote(record['id'], safe='')}?line={event['line']}"}],
                })
                continue
            fact: WeeklyFact = {
                "kind": "event",
                "taskId": None,
                "recordId": record["id"],
                "recordType": record["type"],
                "title": record["title"],
                "directionId": dir_id,
                "directionTitle": dir_title,
                "date": day,
                "text": event["text"],
                "sources": sources,
            }
            link = links.get(record["id"], {}).get(event.get("entryId", ""))
            if link:
                if (event.get("manual") or event.get("splitParts")
                        or linked_facts.closed_binding(event, link["factId"]) != link):
                    warnings.append({
                        "text": f'«{record["title"]}», {day} — запись отличается от версии при закрытии.',
                        "sources": [{"kind": "source", "path": path.relative_to(root).as_posix(), "line": event["line"],
                                     "href": f"/#record/{quote(record['id'], safe='')}?line={event['line']}"}],
                    })
                    continue
                fact["factId"] = link["factId"]
            results.append(fact)
    results.sort(key=lambda item: (item["date"], item["recordType"] != "direction", item["title"].casefold()))
    return results


def build_weekly_evidence(root: Path | str, plan_id: str, *, start: str | None = None,
                          end: str | None = None, timezone_name: str = "UTC") -> WeeklyEvidence:
    """Use the frozen dates for state, event dates for inclusion, and close time as the knowledge cutoff."""
    planning = Planning(root)
    with storage.vault_lock(planning.root, write=False):
        path, _, record, _ = planning.find("plan", plan_id)
        plan = planning.plan_view(path, record)
        # Read only the metadata that belongs to the validated seal, never today's links.
        meta = closed_metadata(record) or {}
        links = meta.get("eventLinks", {})
        if plan["status"] != "closed":
            raise ValueError("Для недельного обзора выберите закрытый план.")
        closed = datetime.fromisoformat(plan["closedAt"])
        start, end = review_period(closed, start, end, timezone_name)
        cutoff = closed, "." in plan["closedAt"]
        facts: list[WeeklyFact] = []
        warnings: list[WeeklyWarning] = []
        records, problems = _task_records(planning, plan["items"])
        legacy_rows = [row for row in plan["items"] if not row.get("revision") and not row.get("missing")]
        if legacy_rows:
            source = _snapshot_fact(plan["id"], plan["path"], legacy_rows[0])["sources"]
            warnings.append({"text": f"В {len(legacy_rows)} строках снимка не сохранена ревизия работы. "
                                     "Для этих строк показаны только сведения, зафиксированные в снимке.",
                             "sources": source})
        plan_directions = set()
        for row in plan["items"]:
            if row.get("direction"):
                plan_directions.add(row["direction"])
            snapshot = _snapshot_fact(plan["id"], plan["path"], row)
            facts.append(snapshot)
            notes = []
            identifier = row["id"]
            if identifier in problems and identifier not in records:
                notes.append(f'«{snapshot["title"]}» — карточка событий недоступна: {problems[identifier]}')
            else:
                facts.extend(_events(row, records.get(identifier), cutoff, start, end, snapshot,
                                     planning.root, notes, links.get(identifier, {})))
            for note in dict.fromkeys(notes):
                warnings.append({"text": note, "sources": [snapshot["sources"][0].copy()]})
        facts.extend(_stream_card_events(planning.root, plan_directions, cutoff, start, end, warnings, links))
        events = [row for row in facts if row["kind"] == "event"]
        identities = {row["factId"] for row in events if row.get("factId")}
        expected = sum(start <= link["date"] <= end for card in links.values() for link in card.values())
        if expected > sum(bool(row.get("factId")) for row in events) and not warnings:
            warnings.append({"text": "Не все связанные события доступны в версии на момент закрытия.", "sources": []})
        known = ("eventLinks" in meta and not warnings and all(row.get("factId") for row in events)
                 and len(identities) == len({(row["factId"], row["date"]) for row in events}))
        return {"planId": plan_id, "planTitle": plan["title"], "planPath": plan["path"], "closedAt": plan["closedAt"],
                "eventCount": len(events), "distinctFactCount": len(identities) if known else None,
                "start": start, "end": end, "timezone": timezone_name, "facts": facts, "warnings": warnings}
