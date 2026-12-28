"""Reconcile a sourced Inbox fact on a staged vault. The caller publishes the diff."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..people.visibility_api import require_shared_sources
from ..core.event_calendar import remap_event_basis
from ..core import evidence, linked_facts, state_store, storage
from ..core.linked_facts import marker as event_marker
from ..core.project_layout import MAX_STREAM_SOURCES
from ..core.text_utils import require_line
from ..core.types import IntakeStepError
from ..planning.api import Gantt, GanttGroups, group_card_id, validate_due, work_events
from ..project_records import api as streams
from .event_sources import confirmed_message_basis
from .inbox_core import StepConflictError
from .linked_targets import STREAMS, LinkedTargets, identity
from .routing import Routing


class _FailedCheck(RuntimeError):
    """The staged batch must not publish an unverified write."""


def _entry_id(row: dict[str, Any]) -> str | None:
    return row.get("entryId") or row.get("id")


def _same_source(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return (a.get("available", True) and not a.get("unavailable")
            and b.get("available", True) and not b.get("unavailable")
            and evidence.source_identity(a) == evidence.source_identity(b))


def _matches(row: dict[str, Any], text: str, fact: dict[str, Any]) -> bool:
    sources = fact["sources"] if fact.get("same_as") is True else fact["sources"][:1]
    return (not row.get("deleted") and row["text"] == text
            and any(_same_source(source, cited) for source in row["sources"] for cited in sources))


def _verified(root: Path, fact: dict[str, Any]) -> dict[str, Any]:
    if fact.get("personal") or fact.get("visibility") not in (None, "public", "shared"):
        raise ValueError("Личные наблюдения недоступны для записи в общие карточки.")
    result = dict(fact)
    for key in ("fact_id", "direction", "text"):
        result[key] = require_line(fact.get(key), key)
    for key in ("origin_id", "origin_entry_id", "summary"):
        if fact.get(key) is not None:
            result[key] = require_line(fact[key], key)
    # A saved stream entry and a new confirmation are each checked on intake.
    # Revalidate their union here without dropping any of the original evidence.
    limit = MAX_STREAM_SOURCES if fact.get("origin_entry_id") or fact.get("same_as") else 8
    result["sources"] = evidence.verify_sources(root, fact.get("sources"), allow_originals=True, max_sources=limit)
    try:
        require_shared_sources(root, result["sources"])
    except storage.ConflictError as error:
        raise StepConflictError(str(error), reason_code="source_restricted", mask_reason=True) from error
    if not result["sources"]:
        raise ValueError("Укажите строку источника для факта.")
    result["date"] = validate_due(fact.get("date"))
    if result["date"]:
        evidence.require_event_date(result["date"], result["sources"], result.get("date_basis"), root=root)
    if result.get("reported_on") is not None:
        day = validate_due(result["reported_on"])
        if day:
            result["reported_basis"] = confirmed_message_basis(root, day, result["sources"], result.get("reported_basis"))
    elif result.get("reported_basis") is not None:
        raise ValueError("Для основания сообщения нужна дата сообщения.")
    return result


class _Card:
    def __init__(self, root: Path, target: dict[str, Any]) -> None:
        self.root = root
        self.kind, self.id = target["kind"], target["id"]
        self.plan = target.get("plan_id")
        self.stream = self.kind in STREAMS
        self.state_kind = "gantt_group" if self.kind == "group" else self.kind
        self.state_id = group_card_id(target["plan_id"], self.id) if self.kind == "group" else self.id

    def read(self) -> dict[str, Any]:
        if self.kind == "task":
            return Gantt(self.root).detail(self.id, all_entries=True)
        if self.stream:
            row = streams.read_updates(self.root, self.id, limit=100)
            if row["type"] != self.kind or row.get("warnings"):
                raise storage.ConflictError("Проверьте карточку и полноту доступной истории.")
            while len(row["events"]) < row["total"]:
                page = streams.read_updates(self.root, self.id, limit=100, offset=len(row["events"]))
                row["events"].extend(page["events"])
            row["latest"] = [*row["events"], *row["desk"]]
            if not row["brief"] and streams.has_brief_history(self.root, {"type": self.kind, "id": self.id}):
                row["brief"] = {"manual": True, "deleted": True, "text": ""}
            return row
        service = GanttGroups(self.root)
        row = service.detail(self.plan, self.kind, self.id, limit=100)
        while len(row["latest"]) < row["latestTotal"]:
            page = service.detail(self.plan, self.kind, self.id, limit=100, offset=len(row["latest"]))
            row["latest"].extend(page["latest"])
        return row

    def edit(
        self, row: dict[str, Any], fact: dict[str, Any], field: str, text: str, *, entry_id: str | None = None,
    ) -> dict[str, Any]:
        data: dict[str, Any] = {"actor": "ai", "field": field, "revision": row["revision"], "text": text,
                "sources": fact["sources"]}
        if field == "latest":
            data["date"] = fact["date"]
            if fact.get("date_basis"):
                data["date_basis"] = fact["date_basis"]
            if fact.get("reported_on"):
                data.update(reported_on=fact["reported_on"], reported_basis=fact.get("reported_basis"))
        if entry_id:
            data["entryId"] = entry_id
        distinct = field == "latest" and entry_id is None
        if self.stream:
            if field == "latest":
                data["field"] = "event"
            saved = streams.write_update(self.root, self.id, distinct=distinct, **data)
        elif self.kind == "task":
            saved = Gantt(self.root).edit({**data, "id": self.id}, distinct=distinct)
        else:
            saved = GanttGroups(self.root).edit(self.plan, self.kind, self.id, data, distinct=distinct)
        current = self.read()
        if current["id"] != self.id or current["revision"] != saved["revision"]:
            raise _FailedCheck("После записи изменилась версия карточки.")
        return current

    def markers(self) -> dict[str, Any]:
        return linked_facts.bindings(self.root, self.state_kind, self.state_id)

    def reserve(self, fact_id: str, event: dict[str, Any]) -> dict[str, Any]:
        identifier = _entry_id(event)
        if not identifier:
            raise _FailedCheck("Не удалось подтвердить ID нового события.")
        marker = event_marker(event)
        links = self.markers()
        if any(link["entry"] == identifier and key != fact_id for key, link in links.items()):
            raise storage.ConflictError("Запись уже относится к другому факту. Сверьте оригинал.")
        state_store.write_domain(self.root, self.state_kind, self.state_id, "linkedFacts", {**links, fact_id: marker})
        row = self.read()
        if self.markers().get(fact_id) != marker or not any(
            _entry_id(entry) == identifier and entry == event for entry in row["latest"]
        ):
            raise _FailedCheck("Не удалось проверить сохранённую связь факта с событием.")
        return row

    def corroborate(
        self, row: dict[str, Any], event: dict[str, Any], additional: list[dict[str, Any]],
        date: str | None, fact: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        identifier = _entry_id(event)
        if not identifier or event.get("manual") or event.get("protected") or event.get("author") != "ai":
            raise storage.ConflictError("Дополнение оснований защищённого события требует согласования.")
        limit = MAX_STREAM_SOURCES if self.stream else 8
        if len(event["sources"]) + len(additional) > limit:
            raise ValueError(f"У записи может быть не более {limit} оснований.")
        basis = event.get("dateEvidence")
        combined = [*event["sources"], *additional]
        if date and fact.get("date_basis") and not basis:
            basis = remap_event_basis(fact["date_basis"], fact["sources"], combined)
        reported_on = event.get("reportedOn") or fact.get("reported_on")
        reported_basis = event.get("reportedEvidence")
        if not event.get("reportedOn") and fact.get("reported_basis"):
            reported_basis = remap_event_basis(fact["reported_basis"], fact["sources"], combined)
        if self.stream:
            path, before, record, header = streams.load_stream_card(self.root, self.id)
            entries = streams.load_entries_state(self.root, record)
            if identifier not in entries or record["revision"] != row["revision"]:
                raise storage.ConflictError("Событие отсутствует в рабочей версии карточки.")
            extra = [streams.verify_source(self.root, ref) for ref in additional]
            if event.get("field") == "desk":
                if fact.get("origin_entry_id") != identifier or not fact.get("same_as"):
                    raise storage.ConflictError("Нужно подтверждение конкретного открытого пункта «На столе».")
                body, state = streams.append_desk_sources(self.root, path, record, entries, identifier, extra)
            else:
                body, state = streams.redate_event(
                    self.root, path, record, entries, identifier, date, [*entries[identifier]["sources"], *extra],
                    date_basis=basis, reported_on=reported_on, reported_basis=reported_basis,
                )
            target, old, updated = state_store.prepare_domains(self.root, self.kind, self.id, {"entries": state})
            storage.publish_transaction(self.root, [(path, before, header + body.encode()), (target, old, updated, path)])
            row = self.read()
        else:
            merged = {"date": date, "date_basis": basis, "sources": combined,
                      "reported_on": reported_on, "reported_basis": reported_basis}
            row = self.edit(row, merged, "latest", event["text"], entry_id=identifier)
        saved = [e for e in row["latest"] if _entry_id(e) == identifier]
        if (len(saved) != 1 or saved[0]["text"] != event["text"] or saved[0]["date"] != date
                or saved[0].get("reportedOn") != reported_on or saved[0].get("reportedEvidence") != reported_basis
                or not all(any(_same_source(s, ref) for s in saved[0]["sources"])
                           for ref in (*event["sources"], *additional))):
            raise _FailedCheck("Не удалось подтвердить исходное событие со всеми основаниями.")
        return row, saved[0]


def _locate(
    card: _Card, row: dict[str, Any], fact: dict[str, Any], text: str, *, origin: bool = False,
) -> dict[str, Any] | None:
    links = card.markers()
    reserved = None if origin else links.get(fact["fact_id"])
    claimed = {link["entry"] for key, link in links.items() if key != fact["fact_id"]}
    matches: list[dict[str, Any]] = [
        event for event in row["latest"]
        if _entry_id(event) not in claimed and (_entry_id(event) == reserved["entry"] if reserved else _matches(event, text, fact))
    ]
    if origin and fact.get("origin_entry_id"):
        matches = [event for event in matches if _entry_id(event) == fact["origin_entry_id"]]
    if not matches and not reserved and not origin:
        return None
    if len(matches) != 1:
        raise storage.ConflictError("У события нет однозначного совпадения по тексту и источнику.")
    event = matches[0]
    if event.get("splitParts"):
        raise storage.ConflictError("Событие разделено. Обновляйте его отдельные части.")
    if reserved and (event.get("manual") or event.get("deleted") or event_marker(event) != reserved
                     or fact.get("same_as") is not True and not _matches(event, text, fact)):
        raise storage.ConflictError("Сохранённое событие изменено. Проверьте историю.")
    if reserved or origin:
        for source in event["sources"]:
            if not source.get("available", True) or source.get("unavailable"):
                raise storage.ConflictError("Прежний источник события недоступен.")
            evidence.resolve_source(card.root, source, allow_originals=True, bind_section=card.stream)
    if event.get("date") and fact["date"] and event["date"] != fact["date"]:
        raise storage.ConflictError("У события уже указана другая дата.")
    if event.get("reportedOn") and fact.get("reported_on") and event["reportedOn"] != fact["reported_on"]:
        raise storage.ConflictError("У сообщения уже указана другая дата.")
    return event


def _summary_dates(current: dict[str, Any], entries: list[dict[str, Any]]) -> list[str]:
    """A message header shared with the summary is not the day of the underlying fact."""
    refs = current.get("sources", [])
    for entry in entries:
        if (entry.get("reportedOn") and refs and len(refs) == len(entry["sources"])
                and all(_same_source(old, ref) for old, ref in zip(entry["sources"], refs))):
            return [entry["date"]] if entry.get("date") else []
    return [day for ref in refs for day in evidence.date_spans(ref["quote"]).values()]


def _summary(
    card: _Card, row: dict[str, Any], fact: dict[str, Any], target: dict[str, Any], event: dict[str, Any] | None,
    allowed: list[str], receipt: dict[str, Any],
) -> None:
    proposed = target.get("summary")
    if not proposed and not fact.get("origin_id") and len(fact.get("targets", [])) == 1:
        proposed = fact.get("summary")
    current = row.get("brief") or {}
    if not proposed or proposed == current.get("text"):
        return
    if "summary" not in allowed:
        receipt["summary"] = "not_permitted"
        return
    if current.get("manual") or current.get("protected") or current.get("deleted"):
        receipt["summary"] = "manual_preserved"
        return
    others = [entry for entry in row["latest"] if entry != event and not entry.get("deleted")]
    if not card.stream and card.kind != "task":
        visible = work_events(card.root, card.plan, card.kind, card.id, limit=1, offset=0)
        others.extend(item for item in visible["items"] if not _matches(item, fact["text"], fact))
    day = fact["date"]
    dates = _summary_dates(current, row["latest"])
    if (any(item.get("date") and item["date"] > (day or "") for item in others)
            or current.get("text") and (not day or not dates or max(dates) >= day or any(
                not item.get("date") or item["date"] >= day for item in others))):
        receipt["summary"] = "newer_preserved"
        return
    try:
        updated = card.edit(row, fact, "brief", proposed)
    except ValueError as error:
        receipt.update(summary="needs_review", reason=str(error))
        return
    if not updated.get("brief") or not _matches(updated["brief"], proposed, fact):
        raise _FailedCheck("Не удалось проверить сводку и её основание.")
    receipt.update(summary="updated", revision=updated["revision"])


def _visible(card: _Card, fact: dict[str, Any], text: str) -> bool:
    """Also check a task written by a different batch or before this reconciliation."""
    offset = 0
    while True:
        page = work_events(card.root, card.plan, card.kind, card.id, limit=100, offset=offset)
        if any(_matches({**entry, **effect}, text, fact)
               for entry in page["items"] for effect in entry.get("effects", [{}])):
            return True
        if not page["truncated"]:
            return False
        offset += len(page["items"])


def _permissions(root: Path, target: dict[str, Any], rule: dict[str, Any]) -> list[str]:
    if "targetDirectionId" not in target:
        scope = "project_fields" if target["kind"] == "project" or target.get("project") else "direction_fields"
        return list(rule[scope])
    directions = list(storage.record_headers(root, ("direction",), {target["targetDirectionId"]}))
    if len(directions) != 1:
        raise IntakeStepError("Проверьте направление адресата.", reason_code="invalid_target_link")
    destination = Routing(root).rule(directions[0])
    if destination.get("error"):
        raise IntakeStepError(destination["error"], reason_code="rule_conflict")
    fields = "direction_fields" if "contextProjectId" in target else "project_fields"
    allowed = [field for field in rule["project_fields"] if field in destination[fields]]
    if "event" not in allowed:
        raise IntakeStepError("Проверьте разрешение на события в правилах обоих направлений.", reason_code="rule_conflict")
    return allowed


def _sync(
    root: Path, target: dict[str, Any], fact: dict[str, Any], rule: dict[str, Any],
    routes: LinkedTargets, reflected: dict[str, str],
) -> dict[str, Any]:
    members = routes.resolve(target)
    result = {**identity(target), "history": "existing", "summary": "unchanged"}
    result.update({k: target[k] for k in ("contextProjectId", "targetDirectionId") if k in target})
    if target.get("closed"):
        return {**result, "history": "closed"}
    card = _Card(root, target)
    origin = card.stream and card.id == routes.origin
    allowed = _permissions(root, target, rule)
    if not origin and "event" not in allowed:
        return {**result, "history": "not_permitted", "summary": "not_permitted"}
    row = card.read()
    result["revision"] = row["revision"]
    text = fact["text"] if origin else target.get("text", fact["text"])
    event = _locate(card, row, fact, text, origin=origin)
    if origin and fact.get("same_as"):
        if (card.kind != "direction" or "desk" not in allowed or not event or event.get("field") != "desk"
                or not fact.get("origin_entry_id") or _entry_id(event) != fact["origin_entry_id"]):
            raise storage.ConflictError("Не найден открытый пункт «На столе» с разрешением на подтверждение.")
        extra = [s for s in fact["sources"] if not any(_same_source(s, old) for old in event["sources"])]
        if extra:
            if target.get("revision") != row["revision"]:
                raise StepConflictError("Направление изменилось. Перечитайте пункт «На столе».", reason_code="revision_conflict")
            row, event = card.corroborate(row, event, extra, event["date"], fact)
            result.update(sources_added=len(extra), revision=row["revision"])
        return {**result, "entry_id": _entry_id(event)}
    if origin and event:
        if (routes.shared or fact.get("keyed")) and card.markers().get(fact["fact_id"]) != event_marker(event):
            if event.get("manual") or event.get("protected") or event.get("author") != "ai":
                raise storage.ConflictError("Проверьте исходное событие после ручной правки.")
            row = card.reserve(fact["fact_id"], event)
            result.update(revision=row["revision"])
        # A normal Inbox step has already made its own summary decision. Only a
        # reviewed correction may supply another summary for that exact event.
        if fact.get("recovering") is True and target.get("summary") and event.get("field") == "event":
            stale = target.get("revision") not in (None, row["revision"])
            if stale and target["summary"] != (row.get("brief") or {}).get("text"):
                result.update(summary="needs_review", reason="Карточка изменилась. Перечитайте её перед записью.")
            else:
                _summary(card, row, fact, target, event, allowed, result)
        return {**result, "entry_id": _entry_id(event)}
    linked = any(identifier in members and (text == shown or not target.get("text"))
                 for identifier, shown in reflected.items())
    if not event and not linked and members:
        linked = _visible(card, fact, text)
    additional = [source for source in fact["sources"] if event
                  and not any(_same_source(previous, source) for previous in event["sources"])]
    restore_date = bool(event and not event["date"] and fact["date"] and fact.get("recovering"))
    restore_report = bool(event and not event.get("reportedOn") and fact.get("reported_on"))
    if target.get("revision") not in (None, row["revision"]):
        proposed = target.get("summary") or (fact.get("summary") if not routes.origin else None)
        if (not (event or linked) or restore_date or restore_report or additional
                or proposed and (row.get("brief") or {}).get("text") != proposed):
            raise StepConflictError("Карточка изменилась. Перечитайте её перед записью.", reason_code="revision_conflict")
    if not event and linked:
        result["history"] = "linked"
    elif not event:
        if (card.id in routes.shared or target.get("project") in routes.shared) and not target.get("text"):
            raise IntakeStepError("Опишите последствие факта для нового адресата в text.", reason_code="invalid_target_link")
        row = card.edit(row, fact, "latest", text)
        event = _locate(card, row, fact, text)
        if (not event or event["date"] != fact["date"] or event.get("reportedOn") != fact.get("reported_on")
                or event.get("reportedEvidence") != fact.get("reported_basis")):
            raise _FailedCheck("Не удалось проверить новое событие и его дату.")
        result.update(history="added")
    elif additional or restore_date or restore_report:
        date = fact["date"] if restore_date else event.get("date")
        row, event = card.corroborate(row, event, additional, date, fact)
        if restore_date:
            result.update(date_restored=date)
        if restore_report:
            result.update(reported_on_restored=event["reportedOn"])
        result.update(sources_added=len(additional))
    if event:
        if _entry_id(event) and not event.get("manual") and not event.get("protected") and event.get("author") == "ai":
            if card.markers().get(fact["fact_id"]) != event_marker(event):
                row = card.reserve(fact["fact_id"], event)
                result.update(revision=row["revision"])
        result["entry_id"] = _entry_id(event)
    _summary(card, row, fact, target, event, allowed, result)
    if card.kind == "task" and event:
        reflected[card.id] = event["text"]
        routes.tasks.add(card.id)
        if target.get("project"):
            routes.parents.add(target["project"])
    return result


def sync_fact(root: Path, fact: dict[str, Any]) -> dict[str, Any]:
    """Apply one public fact on an isolated copy. Only the caller commits a validated batch."""
    root = Path(root).resolve()
    with storage.write_lock(root):
        fact = _verified(root, fact)
        directions = list(storage.record_headers(root, ("direction",), {fact["direction"]}))
        if len(directions) != 1:
            raise IntakeStepError("Проверьте ID направления факта.", reason_code="invalid_target_link")
        rule = Routing(root).rule(directions[0])
        if rule.get("error"):
            raise IntakeStepError(rule["error"], reason_code="rule_conflict")
        routes = LinkedTargets(root, fact)
        if routes.origin:
            kind = "direction" if routes.origin == routes.direction else "project"
            origin = {"kind": kind, "id": routes.origin}
            routes.resolve(origin)
            card = _Card(root, origin)
            _locate(card, card.read(), fact, fact["text"], origin=True)
        reflected: dict[str, str] = {}
        items = []
        for target in routes.ordered():
            try:
                items.append(_sync(root, target, fact, rule, routes, reflected))
            except (ValueError, FileNotFoundError) as error:
                if isinstance(error, (IntakeStepError, StepConflictError)):
                    code = error.reason_code
                elif isinstance(error, storage.ConflictError):
                    code = "revision_conflict"
                elif isinstance(error, FileNotFoundError):
                    code = "invalid_target_link"
                else:
                    code = "invalid_value"
                items.append({
                    **identity(target), "history": "needs_review", "summary": "unchanged",
                    "reason": str(error), "reasonCode": code,
                })
        for inherited in routes.inherited(set(reflected)):
            items.append({**inherited, "history": "linked", "summary": "unchanged"})
        return {"fact_id": fact["fact_id"], "items": items}
