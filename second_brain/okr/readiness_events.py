"""Tie Inbox estimates to distinct, reviewed results on the task's own timeline."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Mapping, Optional, Sequence

from ..core import evidence, linked_facts, originals, receipts, state_store, storage
from ..core.project_layout import MAX_STREAM_SOURCES
from ..core.text_utils import normalize, stem_normalized_word, word_stems
from ..core.intake_rules import zero_estimate_permission
from ..people.visibility_api import require_shared_sources
from ..work.api import task_is_inactive
from .okr_core import dated_observation, measured_date

Row = Mapping[str, Any]
Signature = tuple[Optional[tuple[str, str]], set[str]]


# Ordinary word order changes are weak evidence. Keep the roles in explicit
# transitions ("из X в Y", "с X на Y", "from X to Y", "X → Y") distinct.
_TRANSITION = re.compile(
    r'(?:\b(?:из|от|с|from)\s+[«"“]?(\w+)[»"”]?\s+(?:в|на|к|до|to)\s+[«"“]?(\w+)'
    r'|(\w+)[»"”]?\s*(?:→|->|—|–)\s*[«"“]?(\w+))', re.I,
)
_HEADING = re.compile(r"^(?:список вариантов|варианты решения|повестка дня|list of options|agenda)\b", re.I)


def _without_date(text: str) -> str:
    for left, right in reversed(sorted(evidence.date_spans(text))):
        text = text[:left] + " " + text[right:]
    return normalize(re.sub(r"\b\d{1,2}:\d{2}(:\d{2})?\b", "", text)).strip(" .:-—")


def _transition(text: str) -> tuple[str, str] | None:
    match = _TRANSITION.search(text)
    if not match:
        return None
    return stem_normalized_word(match[1] or match[3]), stem_normalized_word(match[2] or match[4])


def _signature(text: str) -> Signature:
    plain = _without_date(text)
    # Search stems leave the genitive plural of adjectives untouched.
    return _transition(plain), {re.sub(r"(?<=\w{4})(?:ен|ых|их)$", "", w) for w in word_stems(plain)}


def _ambiguous(current: Signature, previous: Signature) -> bool:
    left, words = current
    right, old = previous
    if left and right and left != right:
        return False
    if words == old:
        return True
    # A rephrased report of the same transition on the same subject is
    # inconclusive. An explicitly different numbered sample can distinguish it.
    return bool(left and left == right and (words & old) - set(left)
                and not any(w.isdigit() for w in words ^ old))


def _check_novelty(previous: Sequence[Row], source: Row, readings: Sequence[Row], line: str) -> None:
    known = {(row["source"]["ref"], row["source"]["quote"]) for row in readings if row["source"]}
    for old in previous:
        if old.get("field") != "latest":
            continue
        if old.get("sources"):
            known.update((ref["ref"], ref["quote"]) for ref in old["sources"])
        elif old.get("after"):
            # A manual journal entry may record work without a citation.
            known.add(("", old["after"]))
    current = _signature(source["quote"])
    start = line.index(source["quote"])
    end = start + len(source["quote"])
    # The same reference can occur in both journals. Different, disjoint results
    # on one line are allowed, but a shorter excerpt cannot reuse a result.
    for digest, quote in known:
        overlaps = digest == source["ref"] and any(
            match.start() < end and start < match.end() for match in re.finditer(re.escape(quote), line)
        )
        if overlaps or _ambiguous(current, _signature(quote)):
            raise storage.ConflictError(
                "Результат похож на уже известный. Сверьте этап, направление перехода и объект работы. "
                "Для подтверждения прежнего события используйте same_as."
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


def _initial_zero(root: Path, record: Row, decision: dict[str, Any], line: str) -> None:
    source = decision["source"]
    quote = source["quote"]
    date = decision["date"]
    if set(evidence.date_spans(quote).values()) != {date}:
        raise ValueError("Для нулевой оценки нужно датированное основание.")
    if evidence.confirmed_not_started(line, quote):
        return
    if source["id"] == record.get("project") and decision.get("reason"):
        state: Row = state_store.read_state(root, "task", record["id"]) or {}
        if (task_is_inactive(record) or evidence.reports_work(line, quote, date)
                or any(row.get("field") == "latest" and row.get("after")
                       and evidence.reports_work(str(row["after"]), str(row["after"]), row.get("date") or date)
                       for row in state.get("ganttHistory", []))):
            raise storage.ConflictError("Проверьте уже записанное выполнение перед начальной оценкой.")
        project = storage.read_record(storage.find_record(root, source["id"]))
        direction = project.get("direction")
        if project["type"] == "project" and direction:
            rule_revision = zero_estimate_permission(root, direction)
            if rule_revision:
                decision["ruleRevision"] = rule_revision
                return
    raise storage.ConflictError("Без подтверждения начала оставьте поле пустым. Для оценки ноль проверьте шкалу направления.")


def _archived_observation(root: Path, source: Row) -> bool:
    """A standalone archived observation has no batch event to bind to a task."""
    digest = source["id"]
    state = receipts.load_receipt_state(root, digest)
    if not state or not state.get("facts"):
        return False
    raw = receipts.receipt_bytes(receipts.receipt_path(root, digest), digest)
    return bool(raw and not receipts.journal_rows(raw, digest, root=root))


def _check_transfer_subject(record: Row, quote: str, text: str) -> None:
    """A bare handoff of named goods is not proof of progress on any linked task."""
    statement = _without_date(quote)
    if not re.match(r"^(?:принял[аи]?|получил[аи]?|доставил[аи]?|received|accepted|delivered)\s+", statement):
        return
    if re.search(r"\b(?:работ\w*|результат\w*|задач\w*|вс[еюь]|цел[ао]\w*|entire|all)\b", statement):
        return
    if re.search(r"\b(?:ещ[её]|дополнительно|следующ\w*|another|additional)\b", statement):
        return
    # A reviewed, task-specific consequence may name the target instead of the original.
    subject = set(word_stems(record["title"]))
    if not subject.intersection(word_stems(statement + " " + text)):
        raise storage.ConflictError("Сверьте объект передачи с задачей и укажите подтверждённое последствие для неё.")


def validate_estimate(
    root: Path, record: Row, readings: Sequence[Row], prior: Row | None, decision: dict[str, Any], line: str,
) -> None:
    """Validate an AI estimate before storing it. A measured fact retains its own protection."""
    source = decision["source"]
    value = decision["value"]
    original = evidence.is_original_path(source["path"])
    if value == "0" and any(row["value"] != "0" for row in readings):
        raise storage.ConflictError("Нельзя обнулить сохранённую готовность по отсутствию сведений.")
    if value == "100" and evidence.partial_result(line):
        raise storage.ConflictError("Подтверждена только часть работы. Проверьте оставшийся объём.")
    if prior and prior["kind"] == "fact":
        raise storage.ConflictError("Сохранён измеренный факт. Для новой готовности проверьте следующий замер.")
    if original and not readings and value != "0" and _archived_observation(root, source):
        evidence.require_event_date(decision["date"], [source])
        if not evidence.reports_work(line, source["quote"], decision["date"]):
            raise storage.ConflictError("В исходном наблюдении нужна цитата о результате работы.")
        return
    if original or (prior and (prior["actor"] == "manual" or prior["ownerConfirmed"] or prior.get("workEventId"))):
        decision["workEventId"] = work_event(root, record, readings, prior, decision, line)
        return
    date = decision["date"]
    statement, quote, _ = dated_observation(date, line, source["quote"])
    if value == "0":
        _initial_zero(root, record, decision, line)
    elif not prior and evidence.no_progress_report(statement, quote, date):
        raise storage.ConflictError("Сверьте дату и новый результат перед изменением готовности.")
    elif prior and (date < prior["date"] or not evidence.reports_work(line, source["quote"], date)):
        raise storage.ConflictError("Сверьте дату и новый результат перед изменением готовности.")
    _check_novelty((), source, readings, line)


def work_event(
    root: Path, record: Row, readings: Sequence[Row], prior: Row | None, decision: Row, line: str,
) -> str:
    """Return the existing event ID, never a caller assertion of novelty or authorship."""
    date = measured_date(decision["date"], observed=True)
    source = decision["source"]
    if (task_is_inactive(record) or not decision["reason"]
            or not evidence.is_original_path(source["path"])
            or not (evidence.confirmed_not_started(line, source["quote"]) if decision["value"] == "0"
                    else evidence.reports_work(line, source["quote"], date))
            or _HEADING.match(_without_date(source["quote"]))):
        raise storage.ConflictError("Для переоценки нужны новый результат работы, цитата оригинала и обоснование.")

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
    cited = evidence.source_identity(source)
    matches = [e for key, e in entries.items() if key in linked and isinstance(e, dict)
               and e.get("id") == key and e.get("field") == "latest"
               and e.get("date") == date and not e.get("deleted") and e.get("sources")
               and cited == evidence.source_identity(e["sources"][0])]
    if len(matches) != 1:
        raise storage.ConflictError("Сначала свяжите датированное событие Inbox с работой и точной цитатой оригинала.")
    event = matches[0]
    _check_transfer_subject(record, source["quote"], event["textSnapshot"])
    if (event.get("author") != "ai" or any(row.get("workEventId") == event["id"] for row in readings)
            or linked[event["id"]] != linked_facts.marker({**event, "text": event["textSnapshot"]})):
        raise storage.ConflictError("Проверьте связь события с работой. Оценка сохранена без изменений.")
    # Require the managed text and evidence footer to still be together on the live card.
    block = f'\n{event["textSnapshot"]}\n{event["footer"]}\n'
    if ("\n" + record["body"].replace("\r\n", "\n") + "\n").count(block) != 1:
        raise storage.ConflictError("Событие изменилось. Перечитайте работу.")
    first = next((i for i, row in enumerate(history) if row.get("entryId") == event["id"]), None)
    if first is None or not event.get("updated"):
        raise storage.ConflictError("Не удалось проверить последовательность событий работы.")
    change = history[first]
    # A second item from the same batch can predate our first AI write. It must
    # still pass the original owner's cutoff, including when linked retroactively.
    guards = [row for row in readings if row["actor"] == "manual" or row["ownerConfirmed"]]
    if prior and prior["actor"] == "ai" and not prior["ownerConfirmed"]:
        guards.append(prior)
    if (not originals.timestamp(change.get("updated"))
            or any(not newer_event(root, history, event, guard) for guard in guards)
            or change.get("date") != date or change.get("after") != event["textSnapshot"]
            or not change.get("sources") or cited != evidence.source_identity(change["sources"][0])):
        raise storage.ConflictError("Событие уже было известно или нет подтверждения нового выполнения после оценки.")
    _check_novelty(history[:first], source, readings, line)
    sources = evidence.verify_sources(root, event["sources"], allow_originals=True, max_sources=MAX_STREAM_SOURCES)
    require_shared_sources(root, sources)
    evidence.require_event_date(date, sources, event.get("dateEvidence"), root=root)
    return str(event["id"])
