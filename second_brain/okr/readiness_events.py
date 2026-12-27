"""Tie Inbox estimates and work-linked readiness decisions to reviewed results on the task's own timeline."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from ..core import evidence, linked_facts, originals, receipts, state_store, storage
from ..core.intake_rules import IntakeRules
from ..core.project_layout import MAX_STREAM_SOURCES
from ..core.types import validate_literal_span
from ..people.visibility_api import require_shared_sources
from ..work.api import read_entries as read_gantt_entries, task_is_inactive
from .okr_core import (
    COUNT_SEPARATOR, GROUPED_INTEGER, QUANTITY_PATTERN, UNGROUP_TRANS,
    check_literal_number, check_observation_date, dated_observation, measured_date,
    parse_number, validate_reading_count,
)

INTEGER_PATTERN = rf"(?:{GROUPED_INTEGER}|[0-9]+)"
COUNT_PAIR_RE = re.compile(
    rf"(?<![\w.,:+−/\-])({INTEGER_PATTERN}){COUNT_SEPARATOR}({INTEGER_PATTERN})(?![\w/:%+−-]|[.,][0-9])",
    re.IGNORECASE,
)

Row = Mapping[str, Any]


def citation_key(ref: Mapping[str, Any]) -> tuple[str, str, int | None, str, str | None]:
    line = ref.get("line")
    section = ref.get("section")
    return (
        str(ref["id"]),
        str(ref["ref"]),
        line if isinstance(line, int) else None,
        str(ref["quote"]),
        str(section) if section is not None else None,
    )


def newer_event(root: Path, history: Sequence[Row], event: Row, prior: Row) -> bool:
    """Compare two AI results by original journal position, never by the time the agent ran."""
    identifier = event.get("id")
    if not identifier or not event.get("date") or event["date"] < prior["date"]:
        return False
    current = next((i for i, row in enumerate(history) if row.get("entryId") == identifier), None)
    if current is None:
        return False
    previous = prior.get("workEventId")
    # Older first AI readings kept the primary citation without the event ID.
    # Recover it only from an exact, unambiguous original, never from similar text.
    if (not previous and prior.get("actor") == "ai" and not prior.get("ownerConfirmed")
            and prior.get("kind") == "estimate" and prior.get("source")):
        source = prior["source"]
        if not source.get("unavailable") and evidence.is_original_path(source.get("path", "")):
            known = {row["entryId"] for row in history
                     if row.get("entryId") and row.get("field") == "latest" and row.get("sources")
                     and row.get("date") == prior["date"]
                     and evidence.source_identity(row["sources"][0]) == evidence.source_identity(source)}
            if len(known) == 1:
                previous = next(iter(known))
    if previous:
        if identifier == previous:
            return False
        if event["date"] > prior["date"]:
            return True
        return any(row.get("entryId") == previous for row in history[:current])
    recorded = originals.timestamp(prior.get("recordedAt"))
    if not recorded:
        return bool(event["date"] > prior["date"])
    created = originals.timestamp(history[current].get("updated"))
    if not created or created <= recorded:
        return False
    sources = history[current].get("sources")
    if sources and evidence.is_original_path(sources[0]["path"]):
        arrived = originals.arrival_time(root, sources[0]["id"])
        if arrived and arrived <= recorded:
            return False
    return True


def _initial_zero(root: Path, record: Row, decision: dict[str, Any]) -> None:
    source = decision["source"]
    quote = source["quote"]
    date = decision["date"]
    if set(evidence.date_spans(quote).values()) != {date}:
        raise ValueError("Для нулевой оценки нужно датированное основание.")
    if source["id"] == record.get("project") and decision.get("reason"):
        if task_is_inactive(record):
            raise storage.ConflictError("Проверьте статус задачи перед начальной оценкой.")
        project = storage.read_record(storage.find_record(root, source["id"]))
        direction = project.get("direction")
        if project["type"] == "project" and direction:
            routing = IntakeRules(root)
            rule = routing.rule(routing.direction(direction))
            if (not rule.get("error") and rule.get("revision")
                    and "event" in rule["project_fields"]
                    and rule.get("allow_zero_without_data") is True):
                decision["ruleRevision"] = str(rule["revision"])
                return
    raise storage.ConflictError("Без подтверждения начала оставьте поле пустым. Для оценки ноль проверьте политику направления.")


def _archived_observation(root: Path, source: Row) -> bool:
    """A standalone archived observation has no batch event to bind to a task."""
    digest = source["id"]
    state = receipts.load_receipt_state(root, digest)
    if not state or not state.get("facts"):
        return False
    raw = receipts.receipt_bytes(receipts.receipt_path(root, digest), digest)
    return bool(raw and not receipts.journal_rows(raw, digest, root=root))


def validate_estimate(
    root: Path,
    record: Row,
    readings: Sequence[Row],
    prior: Row | None,
    decision: dict[str, Any],
    line: str,
    *,
    explicit_sources: bool = False,
) -> None:
    """Validate an AI estimate before storing it. A measured fact retains its own protection."""
    source = decision["source"]
    value = decision["value"]
    original = evidence.is_original_path(source["path"])
    if value == "0" and any(row["value"] != "0" for row in readings):
        raise storage.ConflictError("Нельзя обнулить сохранённую готовность по отсутствию сведений.")
    if prior and prior["kind"] == "fact":
        raise storage.ConflictError("Сохранён измеренный факт. Для новой готовности проверьте следующий замер.")
    if (not decision.get("workEventId") and original and not readings
            and value != "0" and _archived_observation(root, source)):
        evidence.require_event_date(decision["date"], decision.get("sources") or [source])
        return
    if (original or decision.get("workEventId")
            or (prior and (prior["actor"] == "manual" or prior["ownerConfirmed"] or prior.get("workEventId")))):
        decision["workEventId"] = work_event(
            root, record, readings, prior, decision, line, explicit_sources=explicit_sources,
        )
        return
    date = decision["date"]
    if value == "0":
        _initial_zero(root, record, decision)
        return
    dated_observation(date, line, source["quote"])
    if prior and date < prior["date"]:
        raise storage.ConflictError("Сверьте дату перед изменением готовности.")


def work_event(
    root: Path,
    record: Row,
    readings: Sequence[Row],
    prior: Row | None,
    decision: Row,
    line: str,
    *,
    explicit_sources: bool = False,
) -> str:
    """Return the verified work event ID, enforcing citation multiset, live card, and history guards."""
    del line
    manual = decision.get("actor") == "manual" or bool(decision.get("ownerConfirmed"))
    date = measured_date(decision["date"], observed=decision.get("kind") == "fact" or not manual)
    work_event_id = decision.get("workEventId")
    sources_input = list(decision.get("sources") or ([decision["source"]] if decision.get("source") else []))
    if (task_is_inactive(record)
            or (decision.get("kind") == "estimate" and not manual and not decision.get("reason"))
            or (not sources_input and not (manual and decision.get("reason")))
            or any(not evidence.is_original_path(s["path"]) for s in sources_input)):
        raise storage.ConflictError("Для привязки к событию работы нужны активная задача, цитата оригинала и обоснование.")

    state = state_store.read_state(root, "task", record["id"])
    if not state:
        raise storage.ConflictError("Сначала свяжите событие Inbox с этой работой.")
    links = linked_facts.validate_bindings(state.get("linkedFacts", {}))
    entries = state.get("ganttEntries", {})
    history = state.get("ganttHistory", [])
    if (not isinstance(entries, dict) or not isinstance(history, list)
            or not all(isinstance(item, dict) for item in history)):
        raise storage.ConflictError("Проверьте журнал и связи событий работы.")
    linked = {link["entry"]: link for link in links.values()}

    if work_event_id is not None:
        event = entries.get(work_event_id)
        if (work_event_id not in linked or not isinstance(event, dict)
                or event.get("id") != work_event_id or event.get("field") != "latest"
                or event.get("date") != date or event.get("deleted")
                or event.get("author") != "ai" or not event.get("sources")):
            raise storage.ConflictError("Проверьте связь события с работой. Оценка сохранена без изменений.")
        event_keys = Counter(citation_key(s) for s in event["sources"])
        if sources_input:
            if explicit_sources:
                if Counter(citation_key(s) for s in sources_input) != event_keys:
                    raise storage.ConflictError("Список источников не совпадает со связанным событием работы.")
            elif citation_key(sources_input[0]) not in event_keys:
                raise storage.ConflictError("Источник не совпадает со связанным событием работы.")
    else:
        candidates = [
            e for key, e in entries.items()
            if key in linked and isinstance(e, dict)
            and e.get("id") == key and e.get("field") == "latest"
            and e.get("date") == date and not e.get("deleted")
            and e.get("author") == "ai" and e.get("sources")
        ]
        if explicit_sources:
            cited_counter = Counter(citation_key(s) for s in sources_input)
            matches = [e for e in candidates if Counter(citation_key(s) for s in e["sources"]) == cited_counter]
        else:
            cited_key = citation_key(sources_input[0])
            matches = [e for e in candidates if any(citation_key(s) == cited_key for s in e["sources"])]
        if len(matches) > 1:
            raise storage.ConflictError("С источником связано несколько событий работы. Укажите workEventId.")
        if len(matches) != 1:
            raise storage.ConflictError("Сначала свяжите датированное событие Inbox с работой и точной цитатой оригинала.")
        event = matches[0]

    if (any(row.get("workEventId") == event["id"] for row in readings)
            or linked[event["id"]] != linked_facts.marker({**event, "text": event["textSnapshot"]})):
        raise storage.ConflictError("Проверьте связь события с работой. Оценка сохранена без изменений.")

    card_lines = record["body"].splitlines(keepends=True)
    live_entries = [
        item for item, _, _ in read_gantt_entries(
            card_lines, "latest", base=record["body_start"], record=record, root=root,
        )
        if item.get("id") == event["id"]
    ]
    if (len(live_entries) != 1 or live_entries[0].get("deleted")
            or live_entries[0].get("author") != "ai"
            or live_entries[0].get("text") != event["textSnapshot"]):
        raise storage.ConflictError("Событие изменилось. Перечитайте работу.")

    last_idx = next(
        (i for i in range(len(history) - 1, -1, -1) if history[i].get("entryId") == event["id"]),
        None,
    )
    if last_idx is None or not event.get("updated"):
        raise storage.ConflictError("Не удалось проверить последовательность событий работы.")
    latest_change = history[last_idx]
    event_sources_counter = Counter(citation_key(s) for s in event["sources"])
    latest_sources = latest_change.get("sources")
    if (not originals.timestamp(latest_change.get("updated"))
            or latest_change.get("date") != date
            or latest_change.get("after") != event["textSnapshot"]
            or not isinstance(latest_sources, list) or not latest_sources
            or Counter(citation_key(s) for s in latest_sources) != event_sources_counter):
        raise storage.ConflictError("Событие уже было известно или нет подтверждения нового выполнения после оценки.")

    if not manual:
        guards = [row for row in readings if row["actor"] == "manual" or row["ownerConfirmed"]]
        if prior and prior["actor"] == "ai" and not prior["ownerConfirmed"]:
            guards.append(prior)
        if any(not newer_event(root, history, event, guard) for guard in guards):
            raise storage.ConflictError("Событие уже было известно или нет подтверждения нового выполнения после оценки.")

    sources = evidence.verify_sources(root, event["sources"], allow_originals=True, max_sources=MAX_STREAM_SOURCES)
    require_shared_sources(root, sources)
    evidence.require_event_date(date, sources, event.get("dateEvidence"), root=root)
    return str(event["id"])


def _check_full_line_number(value: str, date: str, quote: str, full_line: str, literal_span: object) -> None:
    dates = check_observation_date(date, full_line)
    excerpts = [m.span() for m in re.finditer(re.escape(quote), full_line)]
    if not excerpts:
        raise ValueError("Укажите точную цитату из выбранной строки.")
    if literal_span is not None:
        start, end = validate_literal_span(quote, literal_span)
        if any(a < ex[0] + end and ex[0] + start < b for ex in excerpts for a, b in dates):
            raise ValueError("Выбранный участок literal_span пересекается с датой в цитате.")
        for a, _ in excerpts:
            if ((a + start == 0 or not re.match(r"[\w.,+−/-]", full_line[a + start - 1]))
                    and (a + end == len(full_line) or not re.match(r"[\w.,]", full_line[a + end]))):
                return
        raise ValueError("Указанный участок literal_span должен выделять целое число.")
    for match in re.finditer(QUANTITY_PATTERN, full_line):
        if any(a < match.end(1) and match.start(1) < b for a, b in dates):
            continue
        if (any(a <= match.start(1) and match.end(1) <= b for a, b in excerpts)
                and parse_number(match[1].translate(UNGROUP_TRANS)) == value):
            return
    raise ValueError("В цитате не найдено указанное числовое значение.")


def check_fact_evidence(
    value: str,
    date: str,
    quote: str,
    *,
    count: object = None,
    full_line: str | None = None,
    literal_span: object = None,
) -> None:
    if count is None:
        check_literal_number(value, date, quote, literal_span=literal_span)
        if full_line is not None and full_line != quote:
            _check_full_line_number(value, date, quote, full_line, literal_span)
        return
    validate_reading_count(value, count)
    assert isinstance(count, (list, tuple))
    done, total = count
    target = full_line if full_line is not None else quote
    dates = check_observation_date(date, target)
    excerpts = [m.span() for m in re.finditer(re.escape(quote), target)]
    if not excerpts:
        raise ValueError("Укажите точную цитату из выбранной строки.")
    span = validate_literal_span(quote, literal_span) if literal_span is not None else None
    if span is not None and (any(a < span[1] and span[0] < b for a, b in check_observation_date(date, quote))
                             or any(a < ex[0] + span[1] and ex[0] + span[0] < b for ex in excerpts for a, b in dates)):
        raise ValueError("Выбранный участок literal_span пересекается с датой в цитате.")
    for pair in COUNT_PAIR_RE.finditer(target):
        if (any(a < pair.end() and pair.start() < b for a, b in dates)
                or not any(a <= pair.start() and pair.end() <= b for a, b in excerpts)):
            continue
        if span is not None and not any(
                a + span[0] == pair.start() and (pair.end() == a + span[1] or (
                    pair.end() <= a + span[1] <= b and not re.search(r"\d", target[pair.end():a + span[1]])))
                for a, b in excerpts):
            continue
        if [text.translate(UNGROUP_TRANS).lstrip("0") or "0" for text in pair.groups()] == [str(done), str(total)]:
            return
    if span is not None:
        raise ValueError("Участок literal_span не совпадает с указанной парой «выполнено из всего».")
    raise ValueError("В цитате нужна целая пара «выполнено из всего» или «выполнено/всего».")
