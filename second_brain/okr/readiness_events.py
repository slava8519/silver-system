"""A new estimate after a manual edit needs new work on this task's own timeline."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Mapping, Optional, Sequence

from ..core import evidence, linked_facts, originals, state_store, storage
from ..core.text_utils import normalize, stem_normalized_word, word_stems
from ..people.visibility_api import require_shared_sources
from ..work.api import task_is_inactive
from .okr_core import measured_date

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
    return _transition(plain), {re.sub(r"(?<=\w{3})(?:ых|их)$", "", w) for w in word_stems(plain)}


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


def _check_novelty(change: Row, previous: Sequence[Row], source: Row, readings: Sequence[Row], line: str) -> None:
    known = {(row["source"]["ref"], row["source"]["quote"]) for row in readings if row["source"]}
    for old in previous:
        if old.get("field") != "latest":
            continue
        if old.get("entryId") == change["entryId"]:
            raise storage.ConflictError("Эта запись уже учтена в истории работы.")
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


def work_event(
    root: Path, record: Row, readings: Sequence[Row], prior: Row, decision: Row, line: str,
) -> str:
    """Return the existing event ID, never a caller assertion of novelty or authorship."""
    date = measured_date(decision["date"], observed=True)
    source = decision["source"]
    if (task_is_inactive(record) or not decision["reason"]
            or not evidence.is_original_path(source["path"]) or date < prior["date"]
            or not evidence.reports_work(line, source["quote"], date)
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
    created = originals.timestamp(change.get("updated"))
    recorded = originals.timestamp(prior.get("recordedAt"))
    # Old readings have a calendar date only. A later upload does not date a result.
    arrived = originals.arrival_time(root, source["id"])
    if (not created or (recorded and created <= recorded)
            or (recorded and arrived and arrived <= recorded) or (date == prior["date"] and not recorded)
            or change.get("date") != date or change.get("after") != event["textSnapshot"]
            or not change.get("sources") or cited != evidence.source_identity(change["sources"][0])):
        raise storage.ConflictError("Событие уже было известно или нет подтверждения нового выполнения после оценки.")
    _check_novelty(change, history[:first], source, readings, line)
    sources = evidence.verify_sources(root, event["sources"], allow_originals=True)
    require_shared_sources(root, sources)
    evidence.require_event_date(date, sources, event.get("dateEvidence"), root=root)
    return str(event["id"])
